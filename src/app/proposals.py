"""Two-phase ticket creation: the agent drafts a proposal, the user confirms the
exact proposal content through a separate API call, and only then is a ticket
created exactly once. Confirmation is bound to proposal id, version, owner and
content hash; a changed proposal invalidates an earlier confirmation."""

import hashlib
import json
import uuid

import asyncpg

from .context import UserContext
from .domain_client import DomainClient


class ProposalError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status


def content_hash(service_id: str, subject: str, description: str, priority: str) -> str:
    payload = {
        "service_id": service_id,
        "subject": subject,
        "description": description,
        "priority": priority,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


async def upsert_proposal(
    pool: asyncpg.Pool,
    ctx: UserContext,
    dialog_id: str,
    service_id: str,
    subject: str,
    description: str,
    priority: str,
) -> dict:
    h = content_hash(service_id, subject, description, priority)
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """SELECT * FROM ticket_proposals
                   WHERE dialog_id=$1 AND user_id=$2 ORDER BY created_at DESC LIMIT 1 FOR UPDATE""",
                uuid.UUID(dialog_id), ctx.user_id,
            )
            if row and row["state"] == "pending" and row["content_hash"] == h:
                return _proposal(row, changed=False)
            if row:
                row = await conn.fetchrow(
                    """UPDATE ticket_proposals
                       SET service_id=$2, subject=$3, description=$4, priority=$5,
                           content_hash=$6, version=version+1, state='pending'
                       WHERE proposal_id=$1 RETURNING *""",
                    row["proposal_id"], service_id, subject, description, priority, h,
                )
            else:
                row = await conn.fetchrow(
                    """INSERT INTO ticket_proposals
                       (proposal_id,dialog_id,user_id,tenant_id,service_id,subject,description,
                        priority,content_hash,state,version)
                       VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,'pending',1) RETURNING *""",
                    uuid.uuid4(), uuid.UUID(dialog_id), ctx.user_id, ctx.tenant_id,
                    service_id, subject, description, priority, h,
                )
    return _proposal(row, changed=True)


async def get_active(pool: asyncpg.Pool, ctx: UserContext, dialog_id: str) -> dict | None:
    row = await pool.fetchrow(
        """SELECT * FROM ticket_proposals
           WHERE dialog_id=$1 AND user_id=$2 ORDER BY created_at DESC LIMIT 1""",
        uuid.UUID(dialog_id), ctx.user_id,
    )
    return _proposal(row, changed=False) if row else None


async def confirm(
    pool: asyncpg.Pool,
    domain: DomainClient,
    ctx: UserContext,
    proposal_id: str,
    version: int,
    body: dict,
) -> dict:
    prop = await pool.fetchrow(
        "SELECT * FROM ticket_proposals WHERE proposal_id=$1 AND user_id=$2",
        uuid.UUID(proposal_id), ctx.user_id,
    )
    if not prop:
        raise ProposalError(404, "proposal not found")
    if prop["version"] != version:
        raise ProposalError(409, "confirmation refers to a stale proposal version")
    expected = content_hash(
        body.get("service_id", ""), body.get("subject", ""),
        body.get("description", ""), body.get("priority", ""),
    )
    if expected != prop["content_hash"]:
        raise ProposalError(409, "confirmed content does not match the current proposal")

    idem_key = f"prop:{proposal_id}:{version}"
    action = await pool.fetchrow(
        "SELECT ticket_id FROM ticket_actions WHERE proposal_id=$1 AND version=$2",
        uuid.UUID(proposal_id), version,
    )
    if action and action["ticket_id"]:
        return {"ticket_id": action["ticket_id"], "replayed": True}

    await pool.execute(
        "UPDATE ticket_proposals SET state='confirmed' WHERE proposal_id=$1 AND version=$2",
        uuid.UUID(proposal_id), version,
    )
    return await create_for_proposal(pool, domain, ctx, prop)


async def create_for_proposal(
    pool: asyncpg.Pool, domain: DomainClient, ctx: UserContext, prop: asyncpg.Record
) -> dict:
    """Idempotent execution of a confirmed proposal. Safe to call repeatedly:
    the domain idempotency key is derived from proposal id and version."""
    proposal_id = prop["proposal_id"]
    version = prop["version"]
    idem_key = f"prop:{proposal_id}:{version}"
    action = await pool.fetchrow(
        "SELECT ticket_id FROM ticket_actions WHERE proposal_id=$1 AND version=$2",
        proposal_id, version,
    )
    if action and action["ticket_id"]:
        return {"ticket_id": action["ticket_id"], "replayed": True}

    payload = {
        "service_id": prop["service_id"],
        "subject": prop["subject"],
        "description": prop["description"],
        "priority": prop["priority"],
    }
    result = await domain.create_ticket(ctx, payload, idem_key)
    await pool.execute(
        """INSERT INTO ticket_actions(proposal_id,version,user_id,idempotency_key,ticket_id)
           VALUES($1,$2,$3,$4,$5) ON CONFLICT (proposal_id,version) DO NOTHING""",
        proposal_id, version, ctx.user_id, idem_key, result["ticket_id"],
    )
    return {"ticket_id": result["ticket_id"], "replayed": bool(result.get("replayed"))}


def _proposal(row: asyncpg.Record, changed: bool) -> dict:
    return {
        "proposal_id": str(row["proposal_id"]),
        "version": row["version"],
        "service_id": row["service_id"],
        "subject": row["subject"],
        "description": row["description"],
        "priority": row["priority"],
        "state": row["state"],
        "content_hash": row["content_hash"],
        "changed": changed,
    }