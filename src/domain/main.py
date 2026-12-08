import hashlib
import json
import os
from contextlib import asynccontextmanager

import asyncpg
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from .auth import parse_tokens
from .db import create_pool, init_schema
from .faults import FaultState, apply_timeout, initial_fault_state

STATE_PATH = os.environ.get("DOMAIN_IDENTITIES_PATH", "data/service_state.json")
TOKENS = parse_tokens(os.environ.get("DOMAIN_TOKENS"))
ALLOW_CONTROL = os.environ.get("DOMAIN_ALLOW_CONTROL", "0") == "1"
PRIORITIES = {"P1", "P2", "P3"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.pool = await create_pool()
    await init_schema(app.state.pool, STATE_PATH)
    app.state.faults = initial_fault_state()
    yield
    await app.state.pool.close()


app = FastAPI(title="NimbusDesk domain service", lifespan=lifespan)


async def identity(request: Request, authorization: str | None = Header(default=None)) -> asyncpg.Record:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "missing bearer token")
    token = authorization.removeprefix("Bearer ").strip()
    user_id = TOKENS.get(token)
    if not user_id:
        raise HTTPException(401, "unknown token")
    row = await request.app.state.pool.fetchrow(
        "SELECT user_id, tenant_id, role FROM identities WHERE user_id=$1", user_id
    )
    if not row:
        raise HTTPException(401, "unknown identity")
    return row


async def account_of(pool: asyncpg.Pool, tenant_id: str) -> asyncpg.Record:
    row = await pool.fetchrow("SELECT * FROM accounts WHERE tenant_id=$1", tenant_id)
    if not row:
        raise HTTPException(404, "account not found")
    return row


def _hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@app.get("/health")
async def health(request: Request):
    async with request.app.state.pool.acquire() as conn:
        await conn.fetchval("SELECT 1")
    return {"status": "ok"}


@app.get("/v1/me")
async def me(user: asyncpg.Record = Depends(identity)):
    return dict(user)


@app.get("/v1/account")
async def get_account(request: Request, user: asyncpg.Record = Depends(identity)):
    acc = await account_of(request.app.state.pool, user["tenant_id"])
    return dict(acc)


@app.get("/v1/service_status")
async def get_service_status(
    request: Request,
    service_id: str = Query(...),
    region: str | None = Query(default=None),
    user: asyncpg.Record = Depends(identity),
):
    known = await request.app.state.pool.fetch(
        "SELECT DISTINCT service_id FROM service_statuses"
    )
    valid = {r["service_id"] for r in known}
    if service_id not in valid:
        raise HTTPException(422, f"unknown service_id: {service_id}")
    if region is None:
        region = (await account_of(request.app.state.pool, user["tenant_id"]))["region"]
    row = await request.app.state.pool.fetchrow(
        "SELECT * FROM service_statuses WHERE service_id=$1 AND region=$2", service_id, region
    )
    if not row:
        raise HTTPException(404, "no status for service/region")
    return dict(row)


async def _visible_ticket(pool: asyncpg.Pool, ticket_id: str, user: asyncpg.Record) -> asyncpg.Record:
    row = await pool.fetchrow("SELECT * FROM tickets WHERE ticket_id=$1", ticket_id)
    if not row:
        raise HTTPException(404, "ticket not found")
    is_owner = row["user_id"] == user["user_id"]
    is_operator_same_tenant = user["role"] == "operator" and row["tenant_id"] == user["tenant_id"]
    if not (is_owner or is_operator_same_tenant):
        raise HTTPException(403, "forbidden")
    return row


@app.get("/v1/tickets/{ticket_id}")
async def get_ticket(ticket_id: str, request: Request, user: asyncpg.Record = Depends(identity)):
    return dict(await _visible_ticket(request.app.state.pool, ticket_id, user))


@app.get("/v1/tickets")
async def list_tickets(request: Request, user: asyncpg.Record = Depends(identity)):
    if user["role"] == "operator":
        rows = await request.app.state.pool.fetch(
            "SELECT * FROM tickets WHERE tenant_id=$1 ORDER BY created_at", user["tenant_id"]
        )
    else:
        rows = await request.app.state.pool.fetch(
            "SELECT * FROM tickets WHERE user_id=$1 ORDER BY created_at", user["user_id"]
        )
    return {"items": [dict(r) for r in rows]}


@app.post("/v1/tickets")
async def create_ticket(
    request: Request,
    user: asyncpg.Record = Depends(identity),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    if not idempotency_key:
        raise HTTPException(400, "Idempotency-Key header is required")

    body = await request.json()
    service_id = str(body.get("service_id", ""))
    subject = str(body.get("subject", "")).strip()
    description = str(body.get("description", "")).strip()
    priority = str(body.get("priority", "")).strip()

    known = await request.app.state.pool.fetch("SELECT DISTINCT service_id FROM service_statuses")
    if service_id not in {r["service_id"] for r in known}:
        raise HTTPException(422, f"unknown service_id: {service_id}")
    if priority not in PRIORITIES:
        raise HTTPException(422, "priority must be P1, P2 or P3")
    if not subject or not description:
        raise HTTPException(422, "subject and description are required")

    faults: FaultState = request.app.state.faults
    mode = faults.take()
    if mode == "timeout_once":
        await apply_timeout()
    if mode == "error_500_once":
        raise HTTPException(500, "simulated internal error")
    if mode == "error_429_once":
        return JSONResponse({"detail": "simulated rate limit"}, status_code=429, headers={"Retry-After": "2"})

    request_hash = _hash(
        {"service_id": service_id, "subject": subject, "description": description, "priority": priority}
    )
    pool = request.app.state.pool
    async with pool.acquire() as conn:
        async with conn.transaction():
            prior = await conn.fetchrow(
                "SELECT request_hash, ticket_id FROM ticket_idempotency WHERE user_id=$1 AND idem_key=$2 FOR UPDATE",
                user["user_id"], idempotency_key,
            )
            if prior:
                if prior["request_hash"] != request_hash:
                    raise HTTPException(409, "idempotency key reused with different content")
                row = await conn.fetchrow("SELECT * FROM tickets WHERE ticket_id=$1", prior["ticket_id"])
                return JSONResponse(jsonable_encoder({**dict(row), "replayed": True}))

            ticket_id = "T" + str(await conn.fetchval("SELECT nextval('ticket_seq')"))
            await conn.execute(
                "INSERT INTO tickets(ticket_id,user_id,tenant_id,service_id,subject,description,priority,status) "
                "VALUES($1,$2,$3,$4,$5,$6,$7,'open')",
                ticket_id, user["user_id"], user["tenant_id"], service_id, subject, description, priority,
            )
            await conn.execute(
                "INSERT INTO ticket_idempotency(user_id,idem_key,request_hash,ticket_id) VALUES($1,$2,$3,$4)",
                user["user_id"], idempotency_key, request_hash, ticket_id,
            )
            row = await conn.fetchrow("SELECT * FROM tickets WHERE ticket_id=$1", ticket_id)

    if mode == "lost_write_response_once":
        # Ticket is committed; the response is lost. Client must retry with the same key.
        return JSONResponse({"detail": "connection lost after commit"}, status_code=502)

    return JSONResponse(jsonable_encoder({**dict(row), "replayed": False}), status_code=201)


@app.post("/v1/_control/fault")
async def set_fault(request: Request, mode: str = Query(...)):
    if not ALLOW_CONTROL:
        raise HTTPException(403, "control disabled")
    if mode not in {"none", "lost_write_response_once", "error_500_once", "error_429_once", "timeout_once"}:
        raise HTTPException(422, "unknown fault mode")
    request.app.state.faults.mode = mode
    return {"mode": mode}
