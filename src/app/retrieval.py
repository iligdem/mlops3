"""Corpus indexing and retrieval over pgvector.

Design:
- One row per document version in knowledge_documents, one row per chunk in
  knowledge_chunks. Chunk embedding + tsvector for hybrid search.
- Re-indexing the same (document_id, version, index_version) is idempotent:
  existing chunks are left untouched (ON CONFLICT DO NOTHING).
- When a newer current version is indexed, older versions of the same document
  are flipped to status=obsolete and stop participating in normal search.
- Retrieval filters by index_version, current status and user scope *before*
  the text reaches the model. Embedding search and lexical search are fused
  with reciprocal rank fusion.
"""

from dataclasses import dataclass
from typing import Iterable
import re

import asyncpg

from .config import settings
from .embedding import EmbeddingClient

_STOPWORDS = {
    "какой", "какая", "какие", "как", "что", "где", "когда", "сколько", "почему",
    "можно", "ли", "на", "в", "во", "и", "или", "для", "по", "у", "мне", "мой",
    "моя", "моей", "нашей", "наша", "наш", "это", "при", "с", "со", "к", "от",
    "до", "не", "ну", "нужно", "нужна", "пожалуйста", "скажи", "подскажи", "объясни",
    "есть", "сейчас", "нам", "нас", "мы", "я", "вы",
}


def _expand(query: str) -> str:
    """Candidate-only query reformulation: drop interrogatives/filler words and
    keep content tokens (numbers and codes are preserved)."""
    if settings.query_expansion != "concise_keywords":
        return query
    tokens = re.findall(r"[\w\-]+", query.lower())
    kept = [t for t in tokens if t not in _STOPWORDS]
    return " ".join(kept) or query


@dataclass
class Chunk:
    chunk_id: str
    document_id: str
    version: str
    content: str
    score: float
    dense_score: float = 0.0
    lexical_score: float = 0.0


def chunk_text(text: str, size: int, overlap: int) -> list[str]:
    text = text.strip()
    if not text:
        return []
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    pieces: list[str] = []
    for para in paragraphs:
        if len(para) <= size:
            pieces.append(para)
            continue
        start = 0
        while start < len(para):
            end = min(start + size, len(para))
            if end < len(para):
                cut = para.rfind(". ", start, end)
                if cut > start + size // 2:
                    end = cut + 1
            pieces.append(para[start:end].strip())
            if end >= len(para):
                break
            start = max(end - overlap, start + 1)
    # merge tiny pieces into neighbours
    merged: list[str] = []
    for piece in pieces:
        if merged and len(merged[-1]) + len(piece) + 1 <= size:
            merged[-1] = merged[-1] + "\n" + piece
        else:
            merged.append(piece)
    return [m for m in merged if m]


async def index_documents(
    pool: asyncpg.Pool,
    embedder: EmbeddingClient,
    documents: Iterable[dict],
    index_version: int,
) -> dict:
    stats = {"documents": 0, "chunks_inserted": 0, "skipped": 0}
    async with pool.acquire() as conn:
        for doc in documents:
            did, ver = doc["document_id"], str(doc["version"])
            stats["documents"] += 1
            await conn.execute(
                """INSERT INTO knowledge_documents
                   (document_id,version,status,scope,tenant_id,title,content,source_kind,index_version)
                   VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9)
                   ON CONFLICT (document_id,version,index_version) DO NOTHING""",
                did, ver, doc["status"], doc["scope"], doc.get("tenant_id"),
                doc["title"], doc["text"], doc.get("source_kind"), index_version,
            )
            if doc["status"] == "current":
                await conn.execute(
                    """UPDATE knowledge_chunks SET status='obsolete'
                       WHERE document_id=$1 AND version<>$2 AND index_version=$3""",
                    did, ver, index_version,
                )
            existing = await conn.fetchval(
                """SELECT count(*) FROM knowledge_chunks
                   WHERE document_id=$1 AND version=$2 AND index_version=$3""",
                did, ver, index_version,
            )
            if existing:
                stats["skipped"] += 1
                await conn.execute(
                    """UPDATE knowledge_chunks SET status=$1
                       WHERE document_id=$2 AND version=$3 AND index_version=$4""",
                    doc["status"], did, ver, index_version,
                )
                continue

            chunks = chunk_text(doc["text"], settings.chunk_chars, settings.chunk_overlap)
            embed_inputs = [f"{doc['title']}\n{c}" for c in chunks]
            vectors = await embedder.embed(embed_inputs)
            for idx, (content, vec) in enumerate(zip(chunks, vectors)):
                chunk_id = f"{did}::{ver}::{idx}::{index_version}"
                await conn.execute(
                    """INSERT INTO knowledge_chunks
                       (chunk_id,document_id,version,status,scope,tenant_id,index_version,
                        chunk_index,content,embedding,tsv)
                       VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::vector,to_tsvector('simple',$9))
                       ON CONFLICT (chunk_id) DO NOTHING""",
                    chunk_id, did, ver, doc["status"], doc["scope"], doc.get("tenant_id"),
                    index_version, idx, content, _vec(vec),
                )
                stats["chunks_inserted"] += 1
    return stats


def _vec(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.7f}" for x in v) + "]"


async def search_knowledge(
    pool: asyncpg.Pool,
    embedder: EmbeddingClient,
    query: str,
    tenant_id: str,
    role: str,
    top_k: int,
    min_score: float,
    index_version: int,
) -> tuple[list[Chunk], dict]:
    search_query = _expand(query)
    qvec = await embedder.embed_one(search_query)
    scope_clause = """(
        scope='public'
        OR (scope='tenant' AND tenant_id=$3)
        OR (scope='operator' AND tenant_id=$3 AND $4='operator')
    )"""
    candidate_k = max(top_k * 5, 20)

    dense = await pool.fetch(
        f"""SELECT chunk_id,document_id,version,content,
                   1-(embedding <=> $1::vector) AS score
            FROM knowledge_chunks
            WHERE index_version=$2 AND status='current' AND {scope_clause}
            ORDER BY embedding <=> $1::vector LIMIT $5""",
        _vec(qvec), index_version, tenant_id, role, candidate_k,
    )

    lexical = await pool.fetch(
        f"""SELECT chunk_id,document_id,version,content,
                   ts_rank(tsv, plainto_tsquery('simple',$1)) AS score
            FROM knowledge_chunks
            WHERE index_version=$2 AND status='current' AND {scope_clause}
              AND tsv @@ plainto_tsquery('simple',$1)
            ORDER BY score DESC LIMIT $5""",
        search_query, index_version, tenant_id, role, candidate_k,
    )

    fused: dict[str, dict] = {}
    for rank, row in enumerate(dense):
        fused[row["chunk_id"]] = {
            "row": row, "dense": float(row["score"]), "lexical": 0.0, "rrf": 1.0 / (60 + rank + 1)
        }
    for rank, row in enumerate(lexical):
        entry = fused.setdefault(
            row["chunk_id"],
            {"row": row, "dense": 0.0, "lexical": 0.0, "rrf": 0.0},
        )
        entry["lexical"] = float(row["score"])
        entry["rrf"] += 1.0 / (60 + rank + 1)

    ranked = sorted(fused.values(), key=lambda e: (e["rrf"], e["dense"]), reverse=True)
    results = [
        Chunk(
            chunk_id=e["row"]["chunk_id"],
            document_id=e["row"]["document_id"],
            version=e["row"]["version"],
            content=e["row"]["content"],
            score=e["dense"],
            dense_score=e["dense"],
            lexical_score=e["lexical"],
        )
        for e in ranked
        if e["dense"] >= min_score or e["lexical"] > 0
    ][:top_k]

    trace = {
        "query": query,
        "effective_query": search_query,
        "index_version": index_version,
        "filters": {"tenant_id": tenant_id, "role": role, "status": "current", "scope": "public|tenant|operator"},
        "dense_candidates": len(dense),
        "lexical_candidates": len(lexical),
        "top_k": top_k,
        "min_score": min_score,
        "selected": [
            {
                "chunk_id": c.chunk_id,
                "document_id": c.document_id,
                "version": c.version,
                "dense": round(c.dense_score, 4),
                "lexical": round(c.lexical_score, 4),
            }
            for c in results
        ],
    }
    return results, trace
