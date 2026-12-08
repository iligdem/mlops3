"""Load generator: fixed query mix, warmup, levels 1/4/8, 30 requests per level.

Records p50/p95 of full request duration, success rate and throughput.
Usage: APP_BASE_URL=... python3 scripts/load.py <config> <concurrency>
       (omit concurrency to run 1,4,8)
"""

import asyncio
import json
import statistics
import sys
import time
import uuid
from pathlib import Path

import _bootstrap  # noqa: F401
import httpx

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:18000"
TOKENS = ["token-alice", "token-boris", "token-anton"]
MIX = [
    "Какой у меня тариф?",
    "Можно загрузить файл 800 МиБ на Team?",
    "Есть ли сейчас проблема с загрузкой?",
    "Сколько дней хранится корзина на Team?",
    "Проверь статус моего обращения T100.",
]


async def _one(client: httpx.AsyncClient, sem: asyncio.Semaphore, i: int, timeout: float):
    async with sem:
        token = TOKENS[i % len(TOKENS)]
        msg = MIX[i % len(MIX)]
        started = time.perf_counter()
        ok = False
        state = None
        try:
            async with client.stream(
                "POST", BASE + "/v1/chat",
                json={"dialog_id": str(uuid.uuid4()), "message": msg, "idempotency_key": str(uuid.uuid4())},
                headers={"Authorization": f"Bearer {token}"}, timeout=timeout,
            ) as r:
                if r.status_code == 200:
                    async for line in r.aiter_lines():
                        if line.startswith('data: ') and '"state"' in line:
                            try:
                                d = json.loads(line[6:])
                                if d.get("state"):
                                    state = d["state"]
                            except Exception:
                                pass
                    ok = state in (None, "completed")
                else:
                    await r.aread()
        except Exception:
            ok = False
        return ok, (time.perf_counter() - started) * 1000


async def run_level(conc: int, n: int, timeout: float) -> dict:
    sem = asyncio.Semaphore(conc)
    async with httpx.AsyncClient() as client:
        # warmup
        for i in range(min(conc, 3)):
            await _one(client, sem, i, timeout)
        started = time.perf_counter()
        results = await asyncio.gather(*[_one(client, sem, i, timeout) for i in range(n)])
        elapsed = time.perf_counter() - started
    durations = [d for _, d in results]
    ok = sum(1 for o, _ in results if o)
    p50 = statistics.median(durations)
    p95 = sorted(durations)[max(0, int(len(durations) * 0.95) - 1)]
    return {
        "concurrency": conc,
        "requests": n,
        "success": ok,
        "errors": n - ok,
        "p50_ms": round(p50, 1),
        "p95_ms": round(p95, 1),
        "throughput_rps": round(n / elapsed, 3),
        "elapsed_s": round(elapsed, 2),
    }


def main(config: str, concurrency: int | None = None) -> None:
    global BASE
    import os

    BASE = os.environ.get("APP_BASE_URL", BASE)
    timeout = float(os.environ.get("LOAD_TIMEOUT_S", "120"))
    levels = [concurrency] if concurrency else [1, 4, 8]
    out = []
    for level in levels:
        res = asyncio.run(run_level(level, 30, timeout))
        out.append(res)
        print(json.dumps(res, ensure_ascii=False))
    dest = ROOT / "results" / "load" / f"{config}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("saved", dest)


if __name__ == "__main__":
    cfg = sys.argv[1] if len(sys.argv) > 1 else "baseline"
    conc = int(sys.argv[2]) if len(sys.argv) > 2 else None
    main(cfg, conc)
