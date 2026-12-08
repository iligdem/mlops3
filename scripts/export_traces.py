"""Export Jaeger traces to results/traces and build an index with key attributes."""

import json
import os
from pathlib import Path

import httpx

JAEGER = os.environ.get("JAEGER_URL", "http://127.0.0.1:16686")
ROOT = Path(__file__).resolve().parents[1]
KEYS = ("llm.model", "llm.ttft_ms", "llm.retries", "llm.input_tokens", "llm.output_tokens",
        "tool.name", "tool.ok", "agent.limit", "config.version")


def main(limit: int = 80) -> None:
    resp = httpx.get(JAEGER + "/api/traces", params={"service": "nimbus-app", "limit": limit}, timeout=40)
    data = resp.json().get("data", [])
    outdir = ROOT / "results" / "traces"
    outdir.mkdir(parents=True, exist_ok=True)
    lines = ["# Экспорт трасс", "", f"Трасс: {len(data)}", ""]
    for t in data:
        tid = t["traceID"]
        (outdir / f"{tid}.json").write_text(json.dumps(t, ensure_ascii=False), encoding="utf-8")
        ops = {}
        attrs = {}
        for s in t["spans"]:
            ops[s["operationName"]] = ops.get(s["operationName"], 0) + 1
            tags = s.get("tags") or {}
            if isinstance(tags, list):
                tags = {x["key"]: x["value"] for x in tags}
            for k in KEYS:
                if k in tags:
                    attrs[k] = tags[k]
        lines.append(f"- `{tid}` ops={ops} attrs={attrs}")
    (outdir / "index.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:24]))


if __name__ == "__main__":
    main()
