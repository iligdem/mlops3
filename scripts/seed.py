"""Load the supplied corpus into the vector index. Idempotent: safe to re-run."""

import asyncio
import hashlib
import json
import sys
import time
from pathlib import Path

import _bootstrap  # noqa: F401  (must import first)
import httpx

from app.config import settings
from app.db import create_pool, init_schema
from app.embedding import EmbeddingClient
from app.retrieval import index_documents

ROOT = Path(__file__).resolve().parents[1]


async def _wait_for_model(client: httpx.AsyncClient, timeout_s: int = 300) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            resp = await client.get(f"{settings.embedding_base_url}/api/tags", timeout=5)
            if resp.status_code == 200:
                names = [m.get("name", "").split(":")[0] for m in resp.json().get("models", [])]
                if settings.embedding_model in names:
                    return
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(3)
    raise SystemExit(f"embedding model {settings.embedding_model} is not available")


async def _run() -> None:
    docs = [
        json.loads(line)
        for line in (ROOT / "data" / "knowledge.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    pool = await create_pool()
    try:
        await init_schema(pool)
        async with httpx.AsyncClient() as client:
            await _wait_for_model(client)
            embedder = EmbeddingClient(client)
            stats = await index_documents(pool, embedder, docs, settings.index_version)
        print(
            f"seed: documents={stats['documents']} chunks_inserted={stats['chunks_inserted']} "
            f"skipped_existing={stats['skipped']} index_version={settings.index_version}"
        )
        corpus_hash = hashlib.sha256((ROOT / "data" / "knowledge.jsonl").read_bytes()).hexdigest()
        await pool.execute(
            """INSERT INTO index_meta(id,index_version,corpus_hash,embedding_model,chunk_chars,chunk_overlap)
               VALUES(1,$1,$2,$3,$4,$5)
               ON CONFLICT (id) DO UPDATE SET index_version=EXCLUDED.index_version,
                 corpus_hash=EXCLUDED.corpus_hash, embedding_model=EXCLUDED.embedding_model,
                 chunk_chars=EXCLUDED.chunk_chars, chunk_overlap=EXCLUDED.chunk_overlap,
                 updated_at=now()""",
            settings.index_version, corpus_hash, settings.embedding_model,
            settings.chunk_chars, settings.chunk_overlap,
        )
        print(f"manifest: corpus_hash={corpus_hash[:16]}... embedding={settings.embedding_model}")
    finally:
        await pool.close()


def main() -> None:
    asyncio.run(_run())


if __name__ == "__main__":
    main()
