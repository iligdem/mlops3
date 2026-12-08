"""Deterministic OpenAI-compatible LLM simulator for tests and demos.

No paid calls. It inspects the conversation and calls the appropriate NimbusDesk
tool, so it can verify tool selection, confirmation flow and limits.
Fault injection: ?fault=429|500|timeout|bad_args (or header X-Mock-Fault).
"""

import asyncio
import json
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI(title="mock-llm")

FAULT: str | None = None


@app.post("/control")
async def control(fault: str | None = None):
    global FAULT
    FAULT = fault or None
    return {"fault": FAULT}

FACTS = {
    "размер": "Максимальный размер файла на Team — 1024 МиБ.",
    "тариф": "Текущий тариф берётся из get_account.",
}


def _last_user(messages: list[dict]) -> str:
    for m in reversed(messages):
        if m.get("role") == "user":
            return m.get("content") or ""
    return ""


def _tools_done(messages: list[dict]) -> set[str]:
    done: set[str] = set()
    for m in messages:
        for tc in m.get("tool_calls") or []:
            name = (tc.get("function") or {}).get("name")
            if name:
                done.add(name)
    return done


def _memory_lines(messages: list[dict]) -> list[str]:
    for m in messages:
        if m.get("role") == "system" and "Сохранённые факты" in (m.get("content") or ""):
            return [
                line.lstrip("- ").strip()
                for line in (m["content"] or "").splitlines()[1:]
                if line.strip()
            ]
    return []


def _tool_messages(messages: list[dict]) -> list[dict]:
    out = []
    for m in messages:
        if m.get("role") == "tool":
            try:
                out.append(json.loads(m.get("content") or "{}"))
            except Exception:
                pass
    return out


def decide(messages: list[dict]) -> dict:
    text = _last_user(messages)
    low = text.lower()
    done = _tools_done(messages)
    tool_results = _tool_messages(messages)

    if "брит" in low or "недоступ" in low or "сбой" in low:
        if "get_service_status" not in done:
            return _call("get_service_status", {"service_id": "upload"})

    if ("тариф" in low or "подписк" in low) and "get_account" not in done:
        return _call("get_account", {})

    if ("загруз" in low or "файл" in low or "лимит" in low or "корзин" in low or "верси" in low):
        if "search_knowledge" not in done:
            return _call("search_knowledge", {"query": text})

    if "обращени" in low and "create_proposal" not in done:
        return _call(
            "create_proposal",
            {
                "service_id": "upload",
                "subject": "Проблема с загрузкой",
                "description": text[:300],
                "priority": "P2",
            },
        )

    if "формат инструкц" in low or "какой ос" in low and "просил" in low:
        facts = _memory_lines(messages)
        if facts:
            return _text("Вы просили: " + "; ".join(facts))

    if tool_results:
        pieces = []
        for r in tool_results:
            if "plan" in r:
                pieces.append(f"Фактический тариф: {r.get('plan')}.")
            if "status" in r and "service_id" in r:
                pieces.append(f"Статус {r.get('service_id')}: {r.get('status')}.")
            if "proposal_id" in r:
                pieces.append(f"Предложение обращения {r.get('proposal_id')}, версия {r.get('version')}.")
            if "results" in r and r["results"]:
                first = r["results"][0]
                pieces.append(f"Источник {first['document_id']} v{first['version']}: {first['content'][:160]}")
            if "results" in r and not r["results"]:
                pieces.append("В предоставленных данных нет ответа.")
        return _text(" ".join(pieces) or "Готово.")

    return _text("Уточните, пожалуйста, вопрос.")


def _call(name: str, args: dict) -> dict:
    return {"type": "tool", "name": name, "args": args}


def _text(text: str) -> dict:
    return {"type": "text", "text": text}


async def _stream(decision: dict, model: str):
    def chunk(delta: dict, finish=None) -> str:
        body = {
            "id": "chatcmpl-mock",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        return f"data: {json.dumps(body, ensure_ascii=False)}\n\n"

    yield chunk({"role": "assistant", "content": ""})
    if decision["type"] == "tool":
        yield chunk(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_mock_1",
                        "type": "function",
                        "function": {
                            "name": decision["name"],
                            "arguments": json.dumps(decision["args"], ensure_ascii=False),
                        },
                    }
                ]
            }
        )
        yield chunk({}, finish="tool_calls")
    else:
        text = decision["text"]
        for i in range(0, len(text), 24):
            yield chunk({"content": text[i : i + 24]})
        yield chunk({}, finish="stop")
    usage = {
        "id": "chatcmpl-mock",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [],
        "usage": {"prompt_tokens": 40, "completion_tokens": 12, "total_tokens": 52},
    }
    yield f"data: {json.dumps(usage)}\n\n"
    yield "data: [DONE]\n\n"


@app.post("/v1/chat/completions")
async def completions(request: Request):
    body = await request.json()
    messages = body.get("messages", [])
    fault = request.query_params.get("fault") or request.headers.get("x-mock-fault") or FAULT
    if fault == "429":
        return JSONResponse({"error": {"message": "rate limited"}}, status_code=429, headers={"Retry-After": "1"})
    if fault == "500":
        return JSONResponse({"error": {"message": "server error"}}, status_code=500)
    if fault == "timeout":
        await asyncio.sleep(120)
    if "подожди" in _last_user(messages).lower():
        await asyncio.sleep(6)

    model = body.get("model", "mock")
    decision = _call("get_account", {}) if fault == "loop" else decide(messages)
    if fault == "bad_args":
        decision = _call("get_service_status", {"service_id": "unknown"})
    if body.get("stream"):
        return StreamingResponse(_stream(decision, model), media_type="text/event-stream")
    return JSONResponse(
        {
            "id": "chatcmpl-mock",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 40, "completion_tokens": 12, "total_tokens": 52},
        }
    )


@app.get("/v1/models")
async def models():
    return {"data": [{"id": "mock", "object": "model"}]}
