"""Health check: app, mandatory dependencies, and LLM availability separately."""

import json
import sys

import _bootstrap  # noqa: F401
import httpx

BASE = "http://127.0.0.1:18000"


def main(config: str = "baseline") -> None:
    global BASE
    import os

    BASE = os.environ.get("APP_BASE_URL", BASE)
    try:
        r = httpx.get(BASE + "/health", timeout=20)
        body = r.json()
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"app": f"unreachable: {exc}"}, ensure_ascii=False, indent=2))
        sys.exit(1)
    print(json.dumps(body, ensure_ascii=False, indent=2))

    mandatory = [body.get("postgres"), body.get("domain")]
    if body.get("app") != "ok" or any(str(m) != "ok" for m in mandatory):
        print("MANDATORY DEPENDENCIES NOT READY", file=sys.stderr)
        sys.exit(1)
    if str(body.get("llm")) != "ok":
        print("LLM not ready (set DEEPSEEK_API_KEY). App and dependencies are up.", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "baseline")
