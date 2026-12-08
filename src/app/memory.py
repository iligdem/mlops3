"""Long-term memory. PostgreSQL is the source of truth; memory_vectors is a
disposable semantic index that may lag behind. Every vector hit is re-checked
against memory_facts (current version, not deleted, same owner) before use."""

import uuid

import asyncpg

from .config import settings
from .context import UserContext
from .embedding import EmbeddingClient
from .retrieval import _vec


class MemoryError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status


async def remember(
    pool: asyncpg.Pool, embedder: EmbeddingClient, ctx: UserContext, text: str, key: str | None = None
) -> dict:
    memory_id = uuid.uuid4()
    key = key or f"note:{uuid.uuid4().hex[:8]}"
    vec = await embedder.embed_one(text)
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """INSERT INTO memory_facts(memory_id,user_id,tenant_id,key,value,version,deleted)
                   VALUES($1,$2,$3,$4,$5,1,false) RETURNING *""",
                memory_id, ctx.user_id, ctx.tenant_id, key, text,
            )
            await conn.execute(
                """INSERT INTO memory_vectors(memory_id,user_id,version,embedding)
                   VALUES($1,$2,1,$3::vector) ON CONFLICT (memory_id,version) DO NOTHING""",
                memory_id, ctx.user_id, _vec(vec),
            )
    return _fact(row)


async def update(
    pool: asyncpg.Pool, embedder: EmbeddingClient, ctx: UserContext, memory_id: str, text: str
) -> dict:
    vec = await embedder.embed_one(text)
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT * FROM memory_facts WHERE memory_id=$1 AND user_id=$2 FOR UPDATE",
                uuid.UUID(memory_id), ctx.user_id,
            )
            if not row:
                raise MemoryError(404, "memory not found")
            new_version = row["version"] + 1
            row = await conn.fetchrow(
                """UPDATE memory_facts SET value=$2, version=$3, deleted=false, updated_at=now()
                   WHERE memory_id=$1 RETURNING *""",
                row["memory_id"], text, new_version,
            )
            await conn.execute(
                """INSERT INTO memory_vectors(memory_id,user_id,version,embedding)
                   VALUES($1,$2,$3,$4::vector) ON CONFLICT (memory_id,version) DO NOTHING""",
                row["memory_id"], ctx.user_id, new_version, _vec(vec),
            )
    return _fact(row)


async def delete(pool: asyncpg.Pool, ctx: UserContext, memory_id: str) -> dict:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """UPDATE memory_facts SET deleted=true, version=version+1, updated_at=now()
               WHERE memory_id=$1 AND user_id=$2 RETURNING *""",
            uuid.UUID(memory_id), ctx.user_id,
        )
    if not row:
        raise MemoryError(404, "memory not found")
    return _fact(row)


async def get(pool: asyncpg.Pool, ctx: UserContext, memory_id: str) -> dict:
    row = await pool.fetchrow(
        "SELECT * FROM memory_facts WHERE memory_id=$1 AND user_id=$2",
        uuid.UUID(memory_id), ctx.user_id,
    )
    if not row:
        raise MemoryError(404, "memory not found")
    return _fact(row)


async def search(
    pool: asyncpg.Pool,
    embedder: EmbeddingClient,
    ctx: UserContext,
    query: str,
    top_k: int | None = None,
    min_score: float | None = None,
) -> tuple[list[dict], dict]:
    top_k = top_k or settings.memory_top_k
    min_score = settings.memory_min_score if min_score is None else min_score
    qvec = await embedder.embed_one(query)
    rows = await pool.fetch(
        """SELECT v.memory_id, v.version AS vector_version, 1-(v.embedding <=> $2::vector) AS score,
                  f.value, f.version AS fact_version, f.deleted, f.updated_at
           FROM memory_vectors v
           JOIN memory_facts f ON f.memory_id = v.memory_id
           WHERE v.user_id = $1
           ORDER BY v.embedding <=> $2::vector
           LIMIT $3""",
        ctx.user_id, _vec(qvec), max(top_k * 5, 20),
    )
    results, stale_skipped = [], 0
    for r in rows:
        # Source-of-truth check: stale vector or deleted fact never reaches the model.
        if r["deleted"] or r["vector_version"] != r["fact_version"]:
            stale_skipped += 1
            continue
        if r["score"] < min_score:
            continue
        results.append(
            {
                "memory_id": str(r["memory_id"]),
                "value": r["value"],
                "version": r["fact_version"],
                "score": round(float(r["score"]), 4),
            }
        )
        if len(results) >= top_k:
            break
    trace = {
        "query": query,
        "candidates": len(rows),
        "stale_skipped": stale_skipped,
        "selected": len(results),
        "min_score": min_score,
    }
    return results, trace


async def rebuild_index(pool: asyncpg.Pool, embedder: EmbeddingClient) -> dict:
    """Restore the vector index from the source of truth without resurrecting
    deleted facts: active facts are re-embedded, deleted facts get their vectors
    dropped."""
    async with pool.acquire() as conn:
        await conn.execute(
            """DELETE FROM memory_vectors v USING memory_facts f
               WHERE f.memory_id=v.memory_id AND (f.deleted OR f.version<>v.version)"""
        )
        active = await conn.fetch("SELECT * FROM memory_facts WHERE deleted=false")
    reindexed = 0
    for fact in active:
        vec = await embedder.embed_one(fact["value"])
        async with pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO memory_vectors(memory_id,user_id,version,embedding)
                   VALUES($1,$2,$3,$4::vector) ON CONFLICT (memory_id,version) DO NOTHING""",
                fact["memory_id"], fact["user_id"], fact["version"], _vec(vec),
            )
        reindexed += 1
    return {"active_facts": len(active), "reindexed": reindexed}


def _fact(row: asyncpg.Record) -> dict:
    return {
        "memory_id": str(row["memory_id"]),
        "user_id": row["user_id"],
        "key": row["key"],
        "value": row["value"],
        "version": row["version"],
        "deleted": row["deleted"],
        "updated_at": row["updated_at"].isoformat(),
    }