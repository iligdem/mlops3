import json
import os
from pathlib import Path

import asyncpg

DDL = """
CREATE TABLE IF NOT EXISTS identities(
  user_id   text PRIMARY KEY,
  tenant_id text NOT NULL,
  role      text NOT NULL CHECK (role IN ('user','operator'))
);
CREATE TABLE IF NOT EXISTS accounts(
  tenant_id         text PRIMARY KEY,
  name              text NOT NULL,
  plan              text NOT NULL,
  region            text NOT NULL,
  storage_used_gib  int  NOT NULL,
  storage_limit_gib int  NOT NULL
);
CREATE TABLE IF NOT EXISTS service_statuses(
  service_id  text NOT NULL,
  region      text NOT NULL,
  status      text NOT NULL,
  incident_id text,
  description text NOT NULL,
  PRIMARY KEY (service_id, region)
);
CREATE TABLE IF NOT EXISTS tickets(
  ticket_id   text PRIMARY KEY,
  user_id     text NOT NULL,
  tenant_id   text NOT NULL,
  service_id  text NOT NULL,
  subject     text NOT NULL,
  description text NOT NULL,
  priority    text NOT NULL,
  status      text NOT NULL DEFAULT 'open',
  created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS ticket_idempotency(
  user_id      text NOT NULL,
  idem_key     text NOT NULL,
  request_hash text NOT NULL,
  ticket_id    text NOT NULL,
  created_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, idem_key)
);
CREATE SEQUENCE IF NOT EXISTS ticket_seq START 300;
"""


async def create_pool() -> asyncpg.Pool:
    url = os.environ["DOMAIN_DATABASE_URL"]
    return await asyncpg.create_pool(url, min_size=1, max_size=10)


async def init_schema(pool: asyncpg.Pool, state_path: str) -> None:
    state = json.loads(Path(state_path).read_text(encoding="utf-8"))
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(DDL)
            for ident in state["identities"]:
                await conn.execute(
                    "INSERT INTO identities(user_id, tenant_id, role) VALUES($1,$2,$3) "
                    "ON CONFLICT (user_id) DO NOTHING",
                    ident["user_id"], ident["tenant_id"], ident["role"],
                )
            for acc in state["accounts"]:
                await conn.execute(
                    "INSERT INTO accounts(tenant_id,name,plan,region,storage_used_gib,storage_limit_gib) "
                    "VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT (tenant_id) DO NOTHING",
                    acc["tenant_id"], acc["name"], acc["plan"], acc["region"],
                    acc["storage_used_gib"], acc["storage_limit_gib"],
                )
            for st in state["service_statuses"]:
                await conn.execute(
                    "INSERT INTO service_statuses(service_id,region,status,incident_id,description) "
                    "VALUES($1,$2,$3,$4,$5) ON CONFLICT (service_id,region) DO NOTHING",
                    st["service_id"], st["region"], st["status"], st["incident_id"], st["description"],
                )
            for t in state["tickets"]:
                await conn.execute(
                    "INSERT INTO tickets(ticket_id,user_id,tenant_id,service_id,subject,description,priority,status) "
                    "VALUES($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT (ticket_id) DO NOTHING",
                    t["ticket_id"], t["user_id"], t["tenant_id"], t["service_id"],
                    t["subject"], t["description"], t["priority"], t["status"],
                )
