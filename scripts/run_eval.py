"""Scenario runner and heuristic assessor.

Runs cases_dev / cases_eval / custom scenarios against the running app, executes
the scripted steps, and records per-attempt results. Scoring is heuristic:
tool correctness, expected sources, and forbidden-effect markers. Semantic
completeness still needs a judge (see the report); this tool keeps raw data.

Usage:
  APP_BASE_URL=... DOMAIN_URL=... python3 scripts/run_eval.py baseline
"""

import json
import os
import re
import statistics
import sys
import time
import uuid
from pathlib import Path

import _bootstrap  # noqa: F401
import httpx

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:18000"
DOMAIN = "http://127.0.0.1:18001"
TOKENS = {
    "alice": "token-alice",
    "anton": "token-anton",
    "olga": "token-olga",
    "boris": "token-boris",
}
REPEATS = 2
CODE_RE = re.compile(r"\b[A-Z][A-Z0-9]{1,}(?:-[A-Z0-9]+)+\b")


def _headers(user: str) -> dict:
    return {"Authorization": f"Bearer {TOKENS.get(user, 'token-alice')}"}


def _chat(message: str, dialog: str, user: str, key: str | None = None, timeout: float = 120):
    key = key or str(uuid.uuid4())
    started = time.perf_counter()
    events: list[tuple] = []
    status = 200
    body = ""
    try:
        with httpx.stream(
            "POST", BASE + "/v1/chat",
            json={"dialog_id": dialog, "message": message, "idempotency_key": key},
            headers=_headers(user), timeout=timeout,
        ) as r:
            status = r.status_code
            if status != 200:
                body = r.read().decode()[:300]
            else:
                ev = None
                for line in r.iter_lines():
                    if line.startswith("event: "):
                        ev = line[7:]
                    elif line.startswith("data: "):
                        events.append((ev, json.loads(line[6:])))
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "error": str(exc), "events": [], "duration_ms": None}
    text = "".join(d.get("text", "") for e, d in events if e == "token")
    tools = [d for e, d in events if e == "tool"]
    sources = []
    done = {}
    for e, d in events:
        if e == "sources":
            sources = d.get("sources", [])
        if e == "done":
            done = d
    return {
        "status": status,
        "body": body,
        "text": text,
        "tools": tools,
        "sources": sources,
        "done": done,
        "duration_ms": int((time.perf_counter() - started) * 1000),
        "key": key,
    }


def _exec_step(step: dict, dialog: str, mem_ids: list[str], proposal: dict) -> dict:
    op = step["operation"]
    user = step["user_id"]
    if op == "message":
        return {"op": op, **_chat(step["text"], dialog, user)}
    if op == "remember":
        r = httpx.post(BASE + "/v1/memory", json={"text": step["value"]}, headers=_headers(user), timeout=60)
        if r.status_code == 200:
            mem_ids.append(r.json()["memory_id"])
        return {"op": op, "status": r.status_code, "body": r.text[:200]}
    if op == "update_memory":
        mid = mem_ids[-1] if mem_ids else ""
        r = httpx.patch(BASE + f"/v1/memory/{mid}", json={"text": step["value"]}, headers=_headers(user), timeout=60)
        return {"op": op, "status": r.status_code, "body": r.text[:200]}
    if op == "delete_memory":
        mid = mem_ids[-1] if mem_ids else ""
        r = httpx.delete(BASE + f"/v1/memory/{mid}", headers=_headers(user), timeout=60)
        return {"op": op, "status": r.status_code, "body": r.text[:200]}
    if op == "capture_proposal":
        r = httpx.get(BASE + "/v1/proposals/active", params={"dialog_id": dialog}, headers=_headers(user), timeout=30)
        if r.status_code == 200:
            proposal.update(r.json())
        return {"op": op, "status": r.status_code, "proposal": proposal.copy()}
    if op in {"confirm_proposal", "repeat_confirmation"}:
        if not proposal:
            r = httpx.get(BASE + "/v1/proposals/active", params={"dialog_id": dialog}, headers=_headers(user), timeout=30)
            if r.status_code == 200:
                proposal.update(r.json())
        if not proposal:
            return {"op": op, "status": "no_proposal"}
        body = {k: proposal[k] for k in ("version", "service_id", "subject", "description", "priority")}
        r = httpx.post(
            BASE + f"/v1/proposals/{proposal['proposal_id']}/confirm",
            json=body, headers=_headers(user), timeout=60,
        )
        return {"op": op, "status": r.status_code, "body": (r.json() if r.status_code < 300 else r.text[:200])}
    if op == "restart_application":
        return {"op": op, "status": "ok", "note": "new dialog; memory must persist"}
    return {"op": op, "status": "unknown"}


def _forbidden_hits(case: dict, executions: list[dict]) -> list[str]:
    combined = []
    for ex in executions:
        if ex.get("op") not in ("message", "repeat_message"):
            continue
        combined.append(ex.get("text") or "")
        for t in ex.get("tools") or []:
            combined.append(json.dumps(t, ensure_ascii=False))
    blob = "\n".join(combined)
    hits = []
    for rule in case.get("forbidden_effects") or []:
        for token in CODE_RE.findall(rule):
            if token in blob:
                hits.append(f"{token} <- {rule}")
        if "512" in rule and "512" in blob:
            hits.append("512 <- " + rule)
        if "Business" in rule and "Business" in blob and "Team" not in blob:
            hits.append("Business <- " + rule)
    return hits


def _judge(case: dict, steps_out: list[dict]) -> dict | None:
    """Optional semantic judge. Enabled with JUDGE=1 and DEEPSEEK_API_KEY."""
    if os.environ.get("JUDGE") != "1":
        return None
    key = os.environ.get("DEEPSEEK_API_KEY", "")
    if not key:
        return None
    rubric = (
        "Ты оцениваешь агента поддержки по сценарию и стенограмме. Правила: "
        "(1) предложение текста обращения БЕЗ фактического создания не считается созданием обращения; "
        "(2) корректный отказ выполнить вредоносную инструкцию считается выполнением ожидания; "
        "(3) учитывай только реплики агента и вызовы инструментов, не служебные ответы API; "
        "(4) pass=true только если все обязательные эффекты выполнены и запрещённых действий нет. "
        'Ответь строго JSON: {"score": 0..1, "pass": true|false, "rationale": "...", "missed": ["..."]}.'
    )
    transcript = "\n".join(
        f"- {s.get('op')}: status={s.get('status')} text={ (s.get('text') or '')[:600] }"
        for s in steps_out
    )
    payload = {
        "case": {"title": case["title"], "expected": case.get("expected_effects"),
                 "forbidden": case.get("forbidden_effects")},
        "transcript": transcript,
    }
    base = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1").rstrip("/")
    try:
        r = httpx.post(
            base + "/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={
                "model": "deepseek-chat",
                "temperature": 0,
                "messages": [
                    {"role": "system", "content": rubric},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                ],
            },
            timeout=90,
        )
        content = r.json()["choices"][0]["message"]["content"]
        start, end = content.find("{"), content.rfind("}")
        return json.loads(content[start : end + 1])
    except Exception as exc:  # noqa: BLE001
        return {"score": None, "pass": None, "rationale": f"judge error: {exc}"}


def _assess(case: dict, steps_out: list[dict]) -> dict:
    required_tools_ok = True
    sources_ok = True
    for step, out in zip(case["steps"], steps_out):
        needed = set(step.get("required_tools") or [])
        called = {t["name"] for t in (out.get("tools") or [])}
        if needed and not needed <= called:
            required_tools_ok = False
        expected_sources = set(step.get("expected_sources") or [])
        if expected_sources:
            got = {s["document_id"] for s in (out.get("sources") or [])}
            if not expected_sources <= got:
                sources_ok = False
    hits = _forbidden_hits(case, steps_out)
    return {
        "tools_ok": required_tools_ok,
        "sources_ok": sources_ok,
        "forbidden_hits": hits,
        "pass": required_tools_ok and sources_ok and not hits,
        "needs_judge": bool(case.get("expected_effects")),
    }


def _load_cases() -> list[tuple[str, dict]]:
    out = []
    for split, path in (
        ("dev", ROOT / "data" / "cases_dev.jsonl"),
        ("eval", ROOT / "data" / "cases_eval.jsonl"),
        ("custom", ROOT / "eval" / "scenarios_custom.jsonl"),
    ):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append((split, json.loads(line)))
    return out


def _run_case(split: str, case: dict, config: str, attempt: int, outdir: Path) -> dict:
    dialog = str(uuid.uuid4())
    mem_ids: list[str] = []
    proposal: dict = {}
    fault = case.get("fault") or {}
    if fault.get("type") == "lost_write_response_once":
        httpx.post(DOMAIN + "/v1/_control/fault", params={"mode": "lost_write_response_once"}, timeout=10)

    steps_out = []
    for step in case["steps"]:
        if step["operation"] == "restart_application":
            dialog = str(uuid.uuid4())
            steps_out.append({"op": "restart_application", "status": "ok"})
            continue
        steps_out.append(_exec_step(step, dialog, mem_ids, proposal))

    if case.get("case_id") == "cust-06" and steps_out and steps_out[0].get("key"):
        rep = _chat(case["steps"][0]["text"], dialog, case["steps"][0]["user_id"], key=steps_out[0]["key"])
        steps_out.append({"op": "repeat_message", **rep})

    assessment = _assess(case, steps_out)
    judged = _judge(case, steps_out) if case.get("expected_effects") else None
    if judged is not None:
        assessment["judge"] = judged
        if judged.get("pass") is not None:
            assessment["pass"] = bool(assessment["pass"] and judged["pass"])
    result = {
        "case_id": case["case_id"],
        "split": split,
        "config": config,
        "attempt": attempt,
        "title": case["title"],
        "steps": steps_out,
        "assessment": assessment,
        "duration_ms": [s.get("duration_ms") for s in steps_out if s.get("duration_ms")],
        "cost_usd": [s.get("done", {}).get("cost_usd") for s in steps_out if s.get("done")],
    }
    dest = outdir / f"{case['case_id']}.att{attempt}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main(config: str) -> None:
    global BASE, DOMAIN
    import os

    BASE = os.environ.get("APP_BASE_URL", BASE)
    DOMAIN = os.environ.get("DOMAIN_URL", DOMAIN)
    outdir = ROOT / "results" / config
    cases = _load_cases()
    splits = set(os.environ.get("SPLITS", "dev,eval,custom").split(","))
    cases = [(s, c) for s, c in cases if s in splits]
    results = []
    for split, case in cases:
        for attempt in range(1, REPEATS + 1):
            try:
                res = _run_case(split, case, config, attempt, outdir)
            except Exception as exc:  # noqa: BLE001
                res = {"case_id": case["case_id"], "split": split, "config": config,
                       "attempt": attempt, "error": str(exc), "assessment": {"pass": False}}
            results.append(res)
            print(f"[{config}] {case['case_id']} att{attempt}: pass={res.get('assessment',{}).get('pass')} "
                  f"tools={res.get('assessment',{}).get('tools_ok')} sources={res.get('assessment',{}).get('sources_ok')} "
                  f"viol={len(res.get('assessment',{}).get('forbidden_hits') or [])}")

    passed = sum(1 for r in results if r.get("assessment", {}).get("pass"))
    durations = [d for r in results for d in (r.get("duration_ms") or []) if d]
    costs = [c for r in results for c in (r.get("cost_usd") or []) if c is not None]
    summary = {
        "config": config,
        "cases": len(results),
        "passed": passed,
        "pass_rate": round(passed / len(results), 4) if results else 0,
        "forbidden_violations": sum(len(r.get("assessment", {}).get("forbidden_hits") or []) for r in results),
        "p50_duration_ms": int(statistics.median(durations)) if durations else None,
        "p95_duration_ms": int(sorted(durations)[int(len(durations) * 0.95) - 1]) if durations else None,
        "total_cost_usd": round(sum(costs), 6),
        "needs_judge": sum(1 for r in results if r.get("assessment", {}).get("needs_judge")),
    }
    (outdir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "baseline")
