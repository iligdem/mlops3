"""Version manifest: records exactly which code/config/prompt/tool-schema/corpus
parameters produced a request or a stored result."""

import asyncpg

from .config import settings
from .tools import TOOL_SCHEMA_VERSION


async def build_manifest(pool: asyncpg.Pool) -> dict:
    row = await pool.fetchrow("SELECT * FROM index_meta WHERE id=1")
    return {
        "config_version": settings.config_version,
        "prompt_version": settings.prompt_version,
        "tool_schema_version": TOOL_SCHEMA_VERSION,
        "llm_model": settings.llm_model,
        "llm_temperature": settings.llm_temperature,
        "llm_max_output_tokens": settings.llm_max_output_tokens,
        "embedding_model": settings.embedding_model,
        "index_version": settings.index_version,
        "corpus_hash": row["corpus_hash"] if row else None,
        "chunk_chars": settings.chunk_chars,
        "chunk_overlap": settings.chunk_overlap,
        "retrieval_top_k": settings.top_k,
        "retrieval_min_score": settings.min_score,
        "query_expansion": settings.query_expansion,
    }
