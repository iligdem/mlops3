"""Aggregated operational metrics from PostgreSQL: states, errors, cancels,
retries, limits, tokens, cost, TTFT and calls per request."""

import asyncio
import json
import os
import statistics
from pathlib import Path

import _bootstrap  # noqa: F401
import asyncpg

ROOT = Path(__file__).resolve().parents[1]


def _pct(values, q):
    if not values:
        return None
    values = sorted(values)
    idx = max(0, min(len(values) - 1, int(len(values) * q) - 1))
    return values[idx]


async def _run() -> dict:
    pool = await asyncpg.create_pool(os.environ["APP_DATABASE_URL"], min_size=1, max_size=4)
    async with pool.acquire() as c:
        states = {r["state"]: r["n"] for r in await c.fetch("SELECT state, count(*) n FROM requests GROUP BY state")}
        total = sum(states.values())
        retries = await c.fetchrow("SELECT coalesce(sum(retries),0) s, count(*) FILTER (WHERE retries>0) n FROM requests")
        limits = await c.fetchrow("SELECT count(*) FILTER (WHERE limit_reason IS NOT NULL) n, count(*) FILTER (WHERE limit_reason='repeated_tool_calls') rep, count(*) FILTER (WHERE limit_reason='max_steps') steps FROM requests")
        tok = await c.fetchrow("SELECT coalesce(sum(input_tokens),0) i, coalesce(sum(output_tokens),0) o, coalesce(sum(cost_usd),0) c FROM requests")
        ttft = [r["first_token_ms"] for r in await c.fetch("SELECT first_token_ms FROM requests WHERE state='completed' AND first_token_ms IS NOT NULL")]
        calls = await c.fetchrow("SELECT coalesce(avg(llm_calls),0) lc, coalesce(avg(tool_call_count),0) tc FROM requests WHERE state='completed'")
        dur = [r["duration_ms"] for r in await c.fetch("SELECT duration_ms FROM requests WHERE state='completed' AND duration_ms IS NOT NULL")]
        tools = await c.fetchrow("SELECT count(*) n, count(*) FILTER (WHERE NOT ok) f FROM tool_calls")
    await pool.close()
    completed = states.get("completed", 0)
    return {
        "requests": total,
        "states": states,
        "error_share": round(states.get("failed", 0) / total, 4) if total else 0,
        "cancel_share": round(states.get("cancelled", 0) / total, 4) if total else 0,
        "retries_total": int(retries["s"]),
        "requests_with_retries": int(retries["n"]),
        "limit_requests": int(limits["n"]),
        "limit_repeated_tool_calls": int(limits["rep"]),
        "limit_max_steps": int(limits["steps"]),
        "input_tokens": int(tok["i"]),
        "output_tokens": int(tok["o"]),
        "cost_usd_total": round(float(tok["c"]), 6),
        "cost_usd_per_completed": round(float(tok["c"]) / completed, 6) if completed else None,
        "ttft_ms_p50": _pct(ttft, 0.50),
        "ttft_ms_p95": _pct(ttft, 0.95),
        "duration_ms_p50": _pct(dur, 0.50),
        "duration_ms_p95": _pct(dur, 0.95),
        "avg_llm_calls_per_completed": round(float(calls["lc"]), 2),
        "avg_tool_calls_per_completed": round(float(calls["tc"]), 2),
        "tool_calls": int(tools["n"]),
        "tool_failures": int(tools["f"]),
    }


def main() -> None:
    data = asyncio.run(_run())
    dest = ROOT / "results" / "metrics.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
