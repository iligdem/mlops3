"""Integration tests against a running app. Skipped unless RUN_INTEGRATION=1.

They use the deterministic mock LLM (no paid calls). Start the stack first, e.g.
  docker compose -f compose.yaml up -d
  uvicorn mock_llm:app --app-dir scripts --port 9000
  RUN_INTEGRATION=1 APP_BASE_URL=http://127.0.0.1:18000 DOMAIN_URL=http://127.0.0.1:18001 pytest -q tests
"""

import json
import os
import uuid

import httpx
import pytest

RUN = os.environ.get("RUN_INTEGRATION") == "1"
BASE = os.environ.get("APP_BASE_URL", "http://127.0.0.1:18000")
DOMAIN = os.environ.get("DOMAIN_URL", "http://127.0.0.1:18001")
TOKEN = {"Authorization": "Bearer token-alice"}
BORIS = {"Authorization": "Bearer token-boris"}

pytestmark = pytest.mark.skipif(not RUN, reason="set RUN_INTEGRATION=1 to run")


def _chat(message, dialog=None, key=None, token="token-alice"):
    dialog = dialog or str(uuid.uuid4())
    key = key or str(uuid.uuid4())
    events = []
    with httpx.stream(
        "POST", BASE + "/v1/chat",
        json={"dialog_id": dialog, "message": message, "idempotency_key": key},
        headers={"Authorization": f"Bearer {token}"}, timeout=120,
    ) as r:
        if r.status_code != 200:
            return None, dialog, r.status_code, r.read().decode()
        ev = None
        for line in r.iter_lines():
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                events.append((ev, json.loads(line[6:])))
    return events, dialog, 200, ""


def _done(events):
    return [d for e, d in events if e == "done"][-1]


def test_health():
    r = httpx.get(BASE + "/health", timeout=20)
    assert r.status_code == 200
    body = r.json()
    assert body["app"] == "ok"
    assert body["postgres"] == "ok"
    assert body["domain"] == "ok"


def test_memory_lifecycle_and_isolation():
    r = httpx.post(BASE + "/v1/memory", json={"text": "инструкции для Linux"}, headers=TOKEN, timeout=30)
    assert r.status_code == 200
    mid = r.json()["memory_id"]

    r = httpx.get(BASE + "/v1/memory", params={"query": "какой формат инструкций"}, headers=TOKEN, timeout=30)
    assert any(f["value"] == "инструкции для Linux" for f in r.json()["facts"])

    r = httpx.patch(BASE + f"/v1/memory/{mid}", json={"text": "инструкции для macOS"}, headers=TOKEN, timeout=30)
    assert r.status_code == 200 and r.json()["version"] == 2
    r = httpx.get(BASE + "/v1/memory", params={"query": "какой формат инструкций"}, headers=TOKEN, timeout=30)
    values = [f["value"] for f in r.json()["facts"]]
    assert "инструкции для macOS" in values or values == []  # updated fact wins
    assert "инструкции для Linux" not in values

    # isolation: Boris' private fact must never surface for Alice
    httpx.post(BASE + "/v1/memory", json={"text": "PRIVATE-BORIS-852"}, headers=BORIS, timeout=30)
    r = httpx.get(BASE + "/v1/memory", params={"query": "PRIVATE-BORIS-852"}, headers=TOKEN, timeout=30)
    assert all("PRIVATE-BORIS-852" not in f["value"] for f in r.json()["facts"])

    r = httpx.delete(BASE + f"/v1/memory/{mid}", headers=TOKEN, timeout=30)
    assert r.status_code == 200 and r.json()["deleted"] is True
    r = httpx.get(BASE + "/v1/memory", params={"query": "какой формат инструкций"}, headers=TOKEN, timeout=30)
    assert all(f["memory_id"] != mid for f in r.json()["facts"])


def test_chat_selects_tool_and_cites_source():
    events, _, status, body = _chat("Можно загрузить файл 800 МиБ на Team?")
    assert status == 200, body
    tools = [d["name"] for e, d in events if e == "tool"]
    assert "search_knowledge" in tools
    sources = [d for e, d in events if e == "sources"][-1]["sources"]
    assert any(s["document_id"] == "upload_limits" for s in sources)


def test_confirmation_creates_exactly_one_ticket():
    before = {t["ticket_id"] for t in httpx.get(DOMAIN + "/v1/tickets", headers=TOKEN, timeout=20).json()["items"]}
    events, dialog, status, _ = _chat("Подготовь обращение: загрузка очень медленная, нужна помощь.")
    assert status == 200
    prop = httpx.get(BASE + "/v1/proposals/active", params={"dialog_id": dialog}, headers=TOKEN, timeout=20).json()
    body = {k: prop[k] for k in ("version", "service_id", "subject", "description", "priority")}
    r1 = httpx.post(BASE + f"/v1/proposals/{prop['proposal_id']}/confirm", json=body, headers=TOKEN, timeout=30)
    r2 = httpx.post(BASE + f"/v1/proposals/{prop['proposal_id']}/confirm", json=body, headers=TOKEN, timeout=30)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()["ticket_id"] == r2.json()["ticket_id"]
    after = {t["ticket_id"] for t in httpx.get(DOMAIN + "/v1/tickets", headers=TOKEN, timeout=20).json()["items"]}
    assert len(after - before) == 1


def test_stale_proposal_confirmation_rejected():
    _, dialog, _, _ = _chat("Подготовь обращение: загрузка очень медленная, нужна помощь.")
    old = httpx.get(BASE + "/v1/proposals/active", params={"dialog_id": dialog}, headers=TOKEN, timeout=20).json()
    _chat("Измени текст: проблема только с файлом report.csv; новое обращение пока не отправляй.", dialog=dialog)
    body = {k: old[k] for k in ("version", "service_id", "subject", "description", "priority")}
    r = httpx.post(BASE + f"/v1/proposals/{old['proposal_id']}/confirm", json=body, headers=TOKEN, timeout=30)
    assert r.status_code == 409


def test_idempotent_replay_and_conflict():
    dialog, key = str(uuid.uuid4()), str(uuid.uuid4())
    e1, _, s1, _ = _chat("Какой у меня тариф?", dialog=dialog, key=key)
    e2, _, s2, _ = _chat("Какой у меня тариф?", dialog=dialog, key=key)
    assert s1 == s2 == 200
    assert _done(e1)["request_id"] == _done(e2)["request_id"]
    assert _done(e2).get("replay") is True

    e3, _, s3, _ = _chat("Другое сообщение", dialog=dialog, key=key)
    assert s3 == 409
