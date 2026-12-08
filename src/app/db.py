"""PostgreSQL storage: dialogs, messages, request state, tool log, proposals,
memory (source of truth), and the vector knowledge index (pgvector)."""

import asyncpg

from .config import settings

DDL = """
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS knowledge_documents(
  document_id   text NOT NULL,
  version       text NOT NULL,
  status        text NOT NULL,
  scope         text NOT NULL,
  tenant_id     text,
  title         text NOT NULL,
  content       text NOT NULL,
  source_kind   text,
  index_version int  NOT NULL,
  indexed_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (document_id, version, index_version)
);

CREATE TABLE IF NOT EXISTS knowledge_chunks(
  chunk_id      text PRIMARY KEY,
  document_id   text NOT NULL,
  version       text NOT NULL,
  status        text NOT NULL,
  scope         text NOT NULL,
  tenant_id     text,
  index_version int  NOT NULL,
  chunk_index   int  NOT NULL,
  content       text NOT NULL,
  embedding     vector(1024) NOT NULL,
  tsv           tsvector,
  UNIQUE (document_id, version, index_version, chunk_index)
);
CREATE INDEX IF NOT EXISTS knowledge_chunks_emb ON knowledge_chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS knowledge_chunks_tsv ON knowledge_chunks USING gin (tsv);

CREATE TABLE IF NOT EXISTS dialogs(
  dialog_id  uuid PRIMARY KEY,
  user_id    text NOT NULL,
  tenant_id  text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS messages(
  message_id bigserial PRIMARY KEY,
  dialog_id  uuid NOT NULL,
  request_id uuid,
  role       text NOT NULL,
  content    text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS requests(
  request_id      uuid PRIMARY KEY,
  dialog_id       uuid NOT NULL,
  user_id         text NOT NULL,
  tenant_id       text NOT NULL,
  idempotency_key text NOT NULL,
  request_hash    text NOT NULL,
  state           text NOT NULL,
  user_text       text NOT NULL,
  response_text   text,
  sources         jsonb,
  context_snapshot jsonb,
  manifest        jsonb,
  retries         int NOT NULL DEFAULT 0,
  limit_reason    text,
  error           text,
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now(),
  first_token_ms  int,
  duration_ms     int,
  llm_calls       int NOT NULL DEFAULT 0,
  tool_call_count int NOT NULL DEFAULT 0,
  input_tokens    int NOT NULL DEFAULT 0,
  output_tokens   int NOT NULL DEFAULT 0,
  cost_usd        double precision NOT NULL DEFAULT 0,
  config_version  text NOT NULL,
  UNIQUE (user_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS tool_calls(
  id          bigserial PRIMARY KEY,
  request_id  uuid,
  tool_name   text NOT NULL,
  args        jsonb,
  result      jsonb,
  ok          boolean NOT NULL,
  error       text,
  duration_ms int,
  created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ticket_proposals(
  proposal_id   uuid PRIMARY KEY,
  dialog_id     uuid,
  user_id       text NOT NULL,
  tenant_id     text NOT NULL,
  service_id    text NOT NULL,
  subject       text NOT NULL,
  description   text NOT NULL,
  priority      text NOT NULL,
  content_hash  text NOT NULL,
  state         text NOT NULL DEFAULT 'pending',
  version       int  NOT NULL DEFAULT 1,
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ticket_actions(
  proposal_id     uuid NOT NULL,
  version         int  NOT NULL,
  user_id         text NOT NULL,
  idempotency_key text NOT NULL,
  ticket_id       text,
  created_at      timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (proposal_id, version)
);

CREATE TABLE IF NOT EXISTS memory_facts(
  memory_id  uuid PRIMARY KEY,
  user_id    text NOT NULL,
  tenant_id  text NOT NULL,
  key        text NOT NULL,
  value      text NOT NULL,
  version    int  NOT NULL DEFAULT 1,
  deleted    boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS memory_facts_user_key ON memory_facts(user_id, key);

CREATE TABLE IF NOT EXISTS memory_vectors(
  memory_id  uuid NOT NULL,
  user_id    text NOT NULL,
  version    int  NOT NULL,
  embedding  vector(1024) NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (memory_id, version)
);
CREATE INDEX IF NOT EXISTS memory_vectors_emb ON memory_vectors USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS memory_vectors_user ON memory_vectors(user_id);

CREATE TABLE IF NOT EXISTS index_meta(
  id              int PRIMARY KEY CHECK (id = 1),
  index_version   int  NOT NULL,
  corpus_hash     text NOT NULL,
  embedding_model text NOT NULL,
  chunk_chars     int  NOT NULL,
  chunk_overlap   int  NOT NULL,
  updated_at      timestamptz NOT NULL DEFAULT now()
);
"""


async def create_pool() -> asyncpg.Pool:
    return await asyncpg.create_pool(settings.database_url, min_size=1, max_size=16)


async def init_schema(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        await conn.execute(DDL)
        await conn.execute("ALTER TABLE requests ADD COLUMN IF NOT EXISTS context_snapshot jsonb")
        await conn.execute("ALTER TABLE requests ADD COLUMN IF NOT EXISTS manifest jsonb")
        await conn.execute("ALTER TABLE requests ADD COLUMN IF NOT EXISTS retries int NOT NULL DEFAULT 0")
        await conn.execute("ALTER TABLE requests ADD COLUMN IF NOT EXISTS limit_reason text")
