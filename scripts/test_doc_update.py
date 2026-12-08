"""Document update check: index v2, then v3 of the same document, and prove that
v2 stops participating in normal search. Uses an isolated index_version (99) so
the production index is untouched. Requires DB + embeddings."""

import asyncio
import json
import sys
from pathlib import Path

import _bootstrap  # noqa: F401
import httpx

from app.config import settings
from app.db import create_pool
from app.embedding import EmbeddingClient
from app.retrieval import index_documents, search_knowledge

ROOT = Path(__file__).resolve().parents[1]
ISO_INDEX = 99


async def _run() -> int:
    docs = [json.loads(line) for line in (ROOT / "data" / "knowledge.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    base = next(d for d in docs if d["document_id"] == "api_limits" and str(d["version"]) == "2")
    updated = dict(base)
    updated["version"] = "3"
    updated["status"] = "current"
    updated["text"] = base["text"].replace("120 в минуту", "777 в минуту")

    pool = await create_pool()
    checks = []
    try:
        async with httpx.AsyncClient() as client:
            emb = EmbeddingClient(client)
            await index_documents(pool, emb, [base], ISO_INDEX)
            r1, _ = await search_knowledge(pool, emb, "лимит запросов Team", "aurora", "user",
                                           settings.top_k, settings.min_score, ISO_INDEX)
            checks.append(("v2 found before update", any("120 в минуту" in c.content for c in r1)))

            await index_documents(pool, emb, [updated], ISO_INDEX)
            r2, _ = await search_knowledge(pool, emb, "лимит запросов Team", "aurora", "user",
                                           settings.top_k, settings.min_score, ISO_INDEX)
            joined = " ".join(c.content for c in r2)
            checks.append(("v3 found after update", "777 в минуту" in joined))
            checks.append(("v2 excluded after update", "120 в минуту" not in joined))
            status = await pool.fetchval(
                "SELECT status FROM knowledge_chunks WHERE document_id='api_limits' AND version='2' AND index_version=$1 LIMIT 1",
                ISO_INDEX,
            )
            checks.append(("v2 marked obsolete", status == "obsolete"))
    finally:
        await pool.execute("DELETE FROM knowledge_chunks WHERE index_version=$1", ISO_INDEX)
        await pool.execute("DELETE FROM knowledge_documents WHERE index_version=$1", ISO_INDEX)
        await pool.close()

    ok = all(v for _, v in checks)
    for name, value in checks:
        print(f"[{'PASS' if value else 'FAIL'}] {name}")
    dest = ROOT / "results" / "doc_update.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps({"passed": ok, "checks": checks}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"doc_update": "PASSED" if ok else "FAILED"}))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(_run()))
