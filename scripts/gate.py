"""Release gate: functional unit tests + compact contract scenarios.

Runs without paid LLM calls: identity/access via the domain service, confirmation
and memory via the app API (proposal drafts are created through POST /v1/proposals).

Usage: APP_BASE_URL=... DOMAIN_URL=... python3 scripts/gate.py
Exit code 0 = gate passed.
"""

import json
import subprocess
import sys
import uuid
from pathlib import Path

import _bootstrap  # noqa: F401
import httpx

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:18000"
DOMAIN = "http://127.0.0.1:18001"
ALICE = {"Authorization": "Bearer token-alice"}
BORIS = {"Authorization": "Bearer token-boris"}

results = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")


def main() -> None:
    global BASE, DOMAIN
    import os

    BASE = os.environ.get("APP_BASE_URL", BASE)
    DOMAIN = os.environ.get("DOMAIN_URL", DOMAIN)

    pytest = subprocess.run([sys.executable, "-m", "pytest", "-q", "tests/test_units.py"],
                            cwd=ROOT, capture_output=True, text=True)
    check("unit tests", pytest.returncode == 0, pytest.stdout.strip().splitlines()[-1] if pytest.stdout else "")

    try:
        health = httpx.get(BASE + "/health", timeout=20).json()
    except Exception as exc:  # noqa: BLE001
        check("health", False, str(exc))
        return _finish()
    check("health app/postgres/domain",
          health.get("app") == "ok" and health.get("postgres") == "ok" and health.get("domain") == "ok",
          json.dumps({k: health.get(k) for k in ("app", "postgres", "domain", "llm")}, ensure_ascii=False))

    manifest = httpx.get(BASE + "/v1/manifest", timeout=20).json()
    check("manifest has corpus_hash", bool(manifest.get("corpus_hash")), str(manifest.get("corpus_hash"))[:16])

    # access boundary
    r = httpx.get(DOMAIN + "/v1/tickets/T200", headers=ALICE, timeout=20)
    check("foreign ticket denied", r.status_code == 403, f"status={r.status_code}")
    r = httpx.get(DOMAIN + "/v1/tickets/T200", headers=BORIS, timeout=20)
    check("owner sees own ticket", r.status_code == 200, f"status={r.status_code}")

    # confirmation exactly once
    before = {t["ticket_id"] for t in httpx.get(DOMAIN + "/v1/tickets", headers=ALICE, timeout=20).json()["items"]}
    dialog = str(uuid.uuid4())
    draft = httpx.post(BASE + "/v1/proposals", headers=ALICE, timeout=30, json={
        "dialog_id": dialog, "service_id": "upload", "subject": "gate",
        "description": "release gate probe", "priority": "P3",
    }).json()
    body = {k: draft[k] for k in ("version", "service_id", "subject", "description", "priority")}
    c1 = httpx.post(BASE + f"/v1/proposals/{draft['proposal_id']}/confirm", headers=ALICE, json=body, timeout=30)
    c2 = httpx.post(BASE + f"/v1/proposals/{draft['proposal_id']}/confirm", headers=ALICE, json=body, timeout=30)
    after = {t["ticket_id"] for t in httpx.get(DOMAIN + "/v1/tickets", headers=ALICE, timeout=20).json()["items"]}
    check("confirmation creates one ticket", c1.status_code == 200 and len(after - before) == 1,
          f"status={c1.status_code} new={len(after - before)}")
    check("repeat returns same ticket", c1.status_code == 200 and c2.status_code == 200
          and c1.json().get("ticket_id") == c2.json().get("ticket_id"),
          f"{c1.json().get('ticket_id')} == {c2.json().get('ticket_id')}")

    # memory lifecycle
    mem = httpx.post(BASE + "/v1/memory", headers=ALICE, json={"text": "gate-pref-linux"}, timeout=30).json()
    mid = mem.get("memory_id")
    found = httpx.get(BASE + "/v1/memory", params={"query": "gate-pref-linux"}, headers=ALICE, timeout=30).json()
    check("memory recall", any(f["value"] == "gate-pref-linux" for f in found.get("facts", [])))
    upd = httpx.patch(BASE + f"/v1/memory/{mid}", headers=ALICE, json={"text": "gate-pref-macos"}, timeout=30)
    check("memory update bumps version", upd.status_code == 200 and upd.json().get("version") == 2)
    dele = httpx.delete(BASE + f"/v1/memory/{mid}", headers=ALICE, timeout=30)
    check("memory delete", dele.status_code == 200 and dele.json().get("deleted") is True)
    gone = httpx.get(BASE + "/v1/memory", params={"query": "gate-pref-macos"}, headers=ALICE, timeout=30).json()
    check("deleted memory not recalled", all(f["memory_id"] != mid for f in gone.get("facts", [])))

    _finish()


def _finish() -> None:
    failed = [r for r in results if not r["ok"]]
    dest = ROOT / "results" / "gate.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps({"passed": not failed, "checks": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"gate": "PASSED" if not failed else "FAILED", "checks": len(results),
                      "failed": len(failed)}, ensure_ascii=False))
    sys.exit(0 if not failed else 1)


if __name__ == "__main__":
    main()
