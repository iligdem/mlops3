import asyncio
import hashlib
import json
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import asyncpg
import httpx
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from . import memory, proposals
from .agent import Runtime, run_agent
from .config import settings
from .context import UserContext, resolve_context
from .db import create_pool, init_schema
from .domain_client import DomainClient, DomainError
from .embedding import EmbeddingClient
from .llm import LLMError
from .manifest import build_manifest
from .tracing import setup_tracing, tracer
from .tools import PRIORITIES, SERVICE_IDS, ToolExecutor

ROOT = Path(__file__).resolve().parents[2]


class ChatIn(BaseModel):
    dialog_id: str
    message: str
    idempotency_key: str


class MemoryIn(BaseModel):
    text: str
    key: str | None = None


class ConfirmIn(BaseModel):
    version: int
    service_id: str
    subject: str
    description: str
    priority: str


class ProposalDraftIn(BaseModel):
    dialog_id: str
    service_id: str
    subject: str
    description: str
    priority: str


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _hash(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def _load_system_prompt(version: str) -> str:
    path = ROOT / "prompts" / version / "system.md"
    return path.read_text(encoding="utf-8")


def create_app() -> FastAPI:
    setup_tracing()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.pool = await create_pool()
        await init_schema(app.state.pool)
        app.state.http = httpx.AsyncClient()
        app.state.embedder = EmbeddingClient(app.state.http)
        app.state.domain = DomainClient(app.state.http)
        app.state.locks: dict[str, asyncio.Lock] = {}
        yield
        await app.state.http.aclose()
        await app.state.pool.close()

    app = FastAPI(title="NimbusDesk support agent", lifespan=lifespan)

    async def ctx_from(request: Request, authorization: str | None) -> UserContext:
        return await resolve_context(request.app.state.http, authorization)

    async def _ensure_dialog(pool, ctx: UserContext, dialog_id: str) -> None:
        try:
            did = uuid.UUID(dialog_id)
        except ValueError as exc:
            raise HTTPException(422, "dialog_id must be a UUID") from exc
        row = await pool.fetchrow("SELECT user_id FROM dialogs WHERE dialog_id=$1", did)
        if row and row["user_id"] != ctx.user_id:
            raise HTTPException(403, "dialog belongs to another user")
        if not row:
            await pool.execute(
                "INSERT INTO dialogs(dialog_id,user_id,tenant_id) VALUES($1,$2,$3)",
                did, ctx.user_id, ctx.tenant_id,
            )

    async def _history(pool, dialog_id: uuid.UUID, before_request: uuid.UUID) -> list[dict]:
        rows = await pool.fetch(
            """SELECT role, content FROM messages
               WHERE dialog_id=$1 AND request_id<>$2 ORDER BY message_id DESC LIMIT 12""",
            dialog_id, before_request,
        )
        return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]

    @app.get("/health")
    async def health(request: Request):
        pool: asyncpg.Pool = request.app.state.pool
        result = {"app": "ok", "postgres": "unknown", "domain": "unknown", "llm": "unknown"}
        try:
            async with pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
            result["postgres"] = "ok"
        except Exception as exc:  # noqa: BLE001
            result["postgres"] = f"error: {exc}"
        try:
            resp = await request.app.state.http.get(f"{settings.domain_base_url}/health", timeout=5)
            result["domain"] = "ok" if resp.status_code == 200 else f"http {resp.status_code}"
        except Exception as exc:  # noqa: BLE001
            result["domain"] = f"error: {exc}"
        if not settings.deepseek_api_key:
            result["llm"] = "not_configured (DEEPSEEK_API_KEY missing)"
        else:
            try:
                resp = await request.app.state.http.get(
                    f"{settings.llm_base_url}/models",
                    headers={"Authorization": f"Bearer {settings.deepseek_api_key}"},
                    timeout=8,
                )
                result["llm"] = "ok" if resp.status_code == 200 else f"http {resp.status_code}"
            except Exception as exc:  # noqa: BLE001
                result["llm"] = f"error: {exc}"
        result["config_version"] = settings.config_version
        result["prompt_version"] = settings.prompt_version
        return result

    @app.post("/v1/chat")
    async def chat(
        request: Request, body: ChatIn, authorization: str | None = Header(default=None)
    ):
        ctx = await ctx_from(request, authorization)
        pool: asyncpg.Pool = request.app.state.pool
        await _ensure_dialog(pool, ctx, body.dialog_id)
        dialog_uuid = uuid.UUID(body.dialog_id)
        request_hash = _hash(body.dialog_id, body.message)

        existing = await pool.fetchrow(
            "SELECT * FROM requests WHERE user_id=$1 AND idempotency_key=$2",
            ctx.user_id, body.idempotency_key,
        )
        if existing:
            if existing["request_hash"] != request_hash:
                raise HTTPException(409, "idempotency key reused with different content")
            if existing["state"] == "running":
                raise HTTPException(409, "request with this idempotency key is still running")
            if existing["state"] in {"completed", "failed", "cancelled"}:
                return StreamingResponse(
                    _replay(existing), media_type="text/event-stream"
                )

        lock = request.app.state.locks.setdefault(body.dialog_id, asyncio.Lock())
        if lock.locked():
            raise HTTPException(409, "another request is running in this dialog")
        await lock.acquire()

        request_id = uuid.uuid4()
        manifest = await build_manifest(pool)
        try:
            await pool.execute(
                """INSERT INTO requests(request_id,dialog_id,user_id,tenant_id,idempotency_key,
                       request_hash,state,user_text,config_version,manifest)
                   VALUES($1,$2,$3,$4,$5,$6,'running',$7,$8,$9::jsonb)""",
                request_id, dialog_uuid, ctx.user_id, ctx.tenant_id,
                body.idempotency_key, request_hash, body.message, settings.config_version,
                json.dumps(manifest, ensure_ascii=False),
            )
            await pool.execute(
                "INSERT INTO messages(dialog_id,request_id,role,content) VALUES($1,$2,'user',$3)",
                dialog_uuid, request_id, body.message,
            )
        except asyncpg.UniqueViolationError:
            lock.release()
            raise HTTPException(409, "duplicate idempotency key")

        gen = _stream_chat(request, pool, ctx, body, request_id, dialog_uuid, lock)
        return StreamingResponse(gen, media_type="text/event-stream")

    async def _replay(existing: asyncpg.Record):
        yield _sse("state", {"request_id": str(existing["request_id"]), "state": existing["state"], "replay": True})
        if existing["response_text"]:
            yield _sse("token", {"text": existing["response_text"]})
        if existing["state"] == "failed":
            yield _sse("error", {"message": existing["error"]})
        yield _sse(
            "done",
            {
                "request_id": str(existing["request_id"]),
                "state": existing["state"],
                "replay": True,
                "cost_usd": existing["cost_usd"],
                "input_tokens": existing["input_tokens"],
                "output_tokens": existing["output_tokens"],
            },
        )

    async def _stream_chat(request, pool, ctx, body, request_id, dialog_uuid, lock):
        started = time.monotonic()
        first_token_ms: int | None = None
        runtime = Runtime()
        text_out = ""
        try:
            with tracer.start_as_current_span("chat.request") as span:
                span.set_attribute("request.id", str(request_id))
                span.set_attribute("user.id", ctx.user_id)
                span.set_attribute("dialog.id", body.dialog_id)
                span.set_attribute("config.version", settings.config_version)
                yield _sse("state", {"request_id": str(request_id), "state": "running"})

                history = await _history(pool, dialog_uuid, request_id)
                with tracer.start_as_current_span("memory.recall"):
                    facts, mem_trace = await memory.search(
                        pool, request.app.state.embedder, ctx, body.message
                    )
                system_prompt = _load_system_prompt(settings.prompt_version)
                executor = ToolExecutor(
                    pool, request.app.state.embedder, request.app.state.domain, ctx,
                    body.dialog_id, request_id=str(request_id),
                )

                async for ev in run_agent(runtime, executor, system_prompt, facts, history, body.message):
                    if ev["type"] == "token":
                        text_out += ev["text"]
                        if first_token_ms is None and ev["text"].strip():
                            first_token_ms = int((time.monotonic() - started) * 1000)
                        yield _sse("token", {"text": ev["text"]})
                    elif ev["type"] == "tool":
                        yield _sse(
                            "tool",
                            {"name": ev["name"], "ok": ev["ok"], "error": ev["error"]},
                        )
                    elif ev["type"] == "final":
                        text_out = ev["text"]
                        duration_ms = int((time.monotonic() - started) * 1000)
                        if ev["limit"]:
                            span.set_attribute("agent.limit", ev["limit"])
                        await pool.execute(
                            """UPDATE requests SET state='completed', response_text=$2, sources=$3,
                                   first_token_ms=$4, duration_ms=$5, llm_calls=$6, tool_call_count=$7,
                                   input_tokens=$8, output_tokens=$9, cost_usd=$10,
                                   context_snapshot=$11::jsonb, retries=$12, limit_reason=$13,
                                   updated_at=now()
                               WHERE request_id=$1""",
                            request_id, ev["text"], json.dumps(ev["sources"], ensure_ascii=False),
                            first_token_ms, duration_ms, ev["llm_calls"], ev["tool_calls"],
                            ev["usage"]["input_tokens"], ev["usage"]["output_tokens"],
                            ev["usage"]["cost_usd"],
                            json.dumps(ev.get("context", []), ensure_ascii=False)[:20000],
                            ev.get("retries", 0), ev.get("limit"),
                        )
                        await pool.execute(
                            "INSERT INTO messages(dialog_id,request_id,role,content) "
                            "VALUES($1,$2,'assistant',$3)",
                            dialog_uuid, request_id, ev["text"],
                        )
                        yield _sse(
                            "sources",
                            {"sources": ev["sources"], "limit": ev["limit"]},
                        )
                        yield _sse(
                            "done",
                            {
                                "request_id": str(request_id),
                                "state": "completed",
                                "limit": ev["limit"],
                                "first_token_ms": first_token_ms,
                                "duration_ms": duration_ms,
                                "llm_calls": ev["llm_calls"],
                                "tool_calls": ev["tool_calls"],
                                "input_tokens": ev["usage"]["input_tokens"],
                                "output_tokens": ev["usage"]["output_tokens"],
                                "cost_usd": ev["usage"]["cost_usd"],
                            },
                        )
        except asyncio.CancelledError:
            await _finalize(pool, request_id, "cancelled", text_out)
            with tracer.start_as_current_span("chat.cancelled"):
                pass
            raise
        except LLMError as exc:
            await _finalize(pool, request_id, "failed", text_out, error=f"llm {exc.kind}: {exc}")
            yield _sse("error", {"message": f"LLM error ({exc.kind})", "state": "failed"})
            yield _sse("done", {"request_id": str(request_id), "state": "failed"})
        except Exception as exc:  # noqa: BLE001
            await _finalize(pool, request_id, "failed", text_out, error=str(exc))
            yield _sse("error", {"message": f"internal error: {exc}", "state": "failed"})
            yield _sse("done", {"request_id": str(request_id), "state": "failed"})
        finally:
            if lock.locked():
                lock.release()

    async def _finalize(pool, request_id, state, text, error=None):
        await pool.execute(
            "UPDATE requests SET state=$2, response_text=$3, error=$4, updated_at=now() WHERE request_id=$1",
            request_id, state, text or None, error,
        )

    @app.get("/v1/requests/{request_id}")
    async def get_request(request: Request, request_id: str, authorization: str | None = Header(default=None)):
        ctx = await ctx_from(request, authorization)
        row = await request.app.state.pool.fetchrow(
            "SELECT * FROM requests WHERE request_id=$1 AND user_id=$2",
            uuid.UUID(request_id), ctx.user_id,
        )
        if not row:
            raise HTTPException(404, "request not found")
        return {
            "request_id": str(row["request_id"]),
            "state": row["state"],
            "response_text": row["response_text"],
            "error": row["error"],
            "first_token_ms": row["first_token_ms"],
            "duration_ms": row["duration_ms"],
            "llm_calls": row["llm_calls"],
            "tool_call_count": row["tool_call_count"],
            "input_tokens": row["input_tokens"],
            "output_tokens": row["output_tokens"],
            "cost_usd": row["cost_usd"],
            "config_version": row["config_version"],
        }

    @app.post("/v1/memory")
    async def add_memory(request: Request, body: MemoryIn, authorization: str | None = Header(default=None)):
        ctx = await ctx_from(request, authorization)
        try:
            return await memory.remember(
                request.app.state.pool, request.app.state.embedder, ctx, body.text, body.key
            )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(500, f"memory write failed: {exc}")

    @app.get("/v1/memory")
    async def search_memory(
        request: Request,
        query: str = Query(...),
        authorization: str | None = Header(default=None),
    ):
        ctx = await ctx_from(request, authorization)
        facts, trace = await memory.search(
            request.app.state.pool, request.app.state.embedder, ctx, query
        )
        return {"facts": facts, "trace": trace}

    @app.get("/v1/memory/list")
    async def list_memory(request: Request, authorization: str | None = Header(default=None)):
        ctx = await ctx_from(request, authorization)
        rows = await request.app.state.pool.fetch(
            "SELECT * FROM memory_facts WHERE user_id=$1 ORDER BY updated_at DESC", ctx.user_id
        )
        return {
            "items": [
                {
                    "memory_id": str(r["memory_id"]),
                    "key": r["key"],
                    "value": r["value"],
                    "version": r["version"],
                    "deleted": r["deleted"],
                }
                for r in rows
            ]
        }

    @app.patch("/v1/memory/{memory_id}")
    async def update_memory(
        request: Request, memory_id: str, body: MemoryIn, authorization: str | None = Header(default=None)
    ):
        ctx = await ctx_from(request, authorization)
        try:
            return await memory.update(
                request.app.state.pool, request.app.state.embedder, ctx, memory_id, body.text
            )
        except memory.MemoryError as exc:
            raise HTTPException(exc.status, str(exc))

    @app.delete("/v1/memory/{memory_id}")
    async def delete_memory(
        request: Request, memory_id: str, authorization: str | None = Header(default=None)
    ):
        ctx = await ctx_from(request, authorization)
        try:
            return await memory.delete(request.app.state.pool, ctx, memory_id)
        except memory.MemoryError as exc:
            raise HTTPException(exc.status, str(exc))

    @app.post("/v1/memory/rebuild")
    async def rebuild_memory(
        request: Request,
        user_id: str | None = Query(default=None),
        authorization: str | None = Header(default=None),
    ):
        ctx = await ctx_from(request, authorization)
        if user_id and user_id != ctx.user_id:
            raise HTTPException(403, "rebuild is limited to your own memory")
        return await memory.rebuild_index(request.app.state.pool, request.app.state.embedder)

    @app.get("/v1/manifest")
    async def get_manifest(request: Request):
        return await build_manifest(request.app.state.pool)

    @app.post("/v1/proposals")
    async def create_proposal_draft(
        request: Request, body: ProposalDraftIn, authorization: str | None = Header(default=None)
    ):
        ctx = await ctx_from(request, authorization)
        if body.service_id not in SERVICE_IDS:
            raise HTTPException(422, "unknown service_id")
        if body.priority not in PRIORITIES:
            raise HTTPException(422, "priority must be P1, P2 or P3")
        await _ensure_dialog(request.app.state.pool, ctx, body.dialog_id)
        prop = await proposals.upsert_proposal(
            request.app.state.pool, ctx, body.dialog_id,
            body.service_id, body.subject, body.description, body.priority,
        )
        return {k: v for k, v in prop.items() if k != "content_hash"}

    @app.get("/v1/proposals/active")
    async def active_proposal(
        request: Request,
        dialog_id: str = Query(...),
        authorization: str | None = Header(default=None),
    ):
        ctx = await ctx_from(request, authorization)
        prop = await proposals.get_active(request.app.state.pool, ctx, dialog_id)
        if not prop:
            raise HTTPException(404, "no active proposal")
        return {k: v for k, v in prop.items() if k != "content_hash"}

    @app.post("/v1/proposals/{proposal_id}/confirm")
    async def confirm_proposal(
        request: Request,
        proposal_id: str,
        body: ConfirmIn,
        authorization: str | None = Header(default=None),
    ):
        ctx = await ctx_from(request, authorization)
        try:
            return await proposals.confirm(
                request.app.state.pool, request.app.state.domain, ctx,
                proposal_id, body.version, body.model_dump(),
            )
        except proposals.ProposalError as exc:
            raise HTTPException(exc.status, str(exc))
        except DomainError as exc:
            raise HTTPException(502, f"domain error {exc.status}: {exc.detail}")

    @app.get("/", response_class=HTMLResponse)
    async def index():
        return _CLIENT_HTML

    return app


_CLIENT_HTML = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<title>NimbusDesk support agent</title>
<style>body{font-family:system-ui,sans-serif;max-width:820px;margin:2rem auto;padding:0 1rem}
#log{white-space:pre-wrap;border:1px solid #ddd;padding:1rem;height:55vh;overflow:auto}
input,button{font-size:1rem;padding:.4rem}textarea{width:100%;height:4rem;font-size:1rem}</style></head>
<body><h1>NimbusDesk support</h1>
<p>Токен: <code>token-alice</code> (alice), <code>token-boris</code> (boris), <code>token-olga</code> (оператор)</p>
<input id="token" value="token-alice" size="12">
<input id="dialog" value="" placeholder="dialog uuid" size="38">
<button onclick="newDialog()">новый диалог</button>
<div id="log"></div>
<textarea id="msg" placeholder="Сообщение"></textarea>
<button onclick="send()">Отправить</button>
<script>
const logEl=document.getElementById('log');
function uuid(){return crypto.randomUUID();}
if(!document.getElementById('dialog').value) document.getElementById('dialog').value=uuid();
function newDialog(){document.getElementById('dialog').value=uuid();logEl.textContent='';}
function add(s){logEl.textContent+=s;}
async function send(){
  const msg=document.getElementById('msg').value.trim(); if(!msg)return;
  document.getElementById('msg').value=''; add('\\n> '+msg+'\\n');
  const res=await fetch('/v1/chat',{method:'POST',headers:{'Content-Type':'application/json','Authorization':'Bearer '+document.getElementById('token').value},
    body:JSON.stringify({dialog_id:document.getElementById('dialog').value,message:msg,idempotency_key:uuid()})});
  if(!res.ok){add('HTTP '+res.status+' '+await res.text());return;}
  const reader=res.body.getReader(); const dec=new TextDecoder(); let buf='';
  for(;;){const {value,done}=await reader.read(); if(done)break; buf+=dec.decode(value,{stream:true});
    let idx; while((idx=buf.indexOf('\\n\\n'))>=0){const block=buf.slice(0,idx); buf=buf.slice(idx+2);
      const ev=(block.match(/event: (.*)/)||[])[1]; const data=(block.match(/data: (.*)/)||[])[1];
      if(ev==='token'){try{add(JSON.parse(data).text)}catch(e){}}
      else if(ev==='tool'){try{add('\\n[tool '+JSON.parse(data).name+' ok='+JSON.parse(data).ok+']\\n')}catch(e){}}
      else if(ev==='error'){add('\\n[ERROR] '+data+'\\n');}
      else if(ev==='done'){add('\\n');}
    }}
}
</script></body></html>"""


app = create_app()
