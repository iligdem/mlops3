"""Bounded agent loop: streaming LLM calls interleaved with validated tools.

Limits: max steps, max tool calls, repeated identical tool calls, input token
budget and total duration. Hitting any limit ends the request with an explicit,
explainable state instead of looping forever.
"""

import json
import time
from dataclasses import dataclass, field
from typing import AsyncIterator

from .config import settings
from .llm import Usage, estimate_tokens, stream_chat
from .tools import TOOL_SCHEMAS, ToolExecutor
from .tracing import tracer


@dataclass
class Runtime:
    max_steps: int = field(default_factory=lambda: settings.max_steps)
    max_tool_calls: int = field(default_factory=lambda: settings.max_tool_calls)
    max_repeated: int = field(default_factory=lambda: settings.max_repeated_tool_calls)
    max_input_tokens: int = field(default_factory=lambda: settings.max_input_tokens)
    max_duration_s: float = field(default_factory=lambda: settings.max_total_duration_s)
    steps: int = 0
    tool_calls: int = 0
    llm_calls: int = 0
    retries: int = 0
    repeat: dict = field(default_factory=dict)
    usage: Usage = field(default_factory=Usage)
    sources: dict = field(default_factory=dict)
    limit: str | None = None
    started: float = field(default_factory=time.monotonic)

    def elapsed(self) -> float:
        return time.monotonic() - self.started


def _limit_message(reason: str) -> str:
    return {
        "max_steps": "Достигнут лимит шагов обработки. Запрос завершён частично: уточните вопрос или "
        "повторите его короче.",
        "tool_calls": "Достигнут лимит вызовов инструментов. Запрос завершён частично.",
        "repeated_tool_calls": "Обнаружен повторяющийся вызов инструмента. Обработка остановлена, "
        "чтобы не зациклиться.",
        "duration": "Превышено максимальное время обработки запроса. Обработка остановлена.",
    }.get(reason, "Запрос завершён по ограничению.")


def _trim(messages: list[dict], runtime: Runtime) -> None:
    def size() -> int:
        total = 0
        for m in messages:
            total += estimate_tokens(m.get("content") or "")
            for tc in m.get("tool_calls") or []:
                total += estimate_tokens(tc["function"].get("arguments") or "")
        return total

    while size() > runtime.max_input_tokens and len(messages) > 3:
        for i in range(1, len(messages) - 1):
            if messages[i]["role"] != "system":
                messages.pop(i)
                break
        else:
            break


async def run_agent(
    runtime: Runtime,
    executor: ToolExecutor,
    system_prompt: str,
    memory_facts: list[dict],
    history: list[dict],
    user_text: str,
) -> AsyncIterator[dict]:
    messages: list[dict] = [{"role": "system", "content": system_prompt}]
    if memory_facts:
        lines = "\n".join(f"- {f['value']}" for f in memory_facts)
        messages.append(
            {
                "role": "system",
                "content": "Сохранённые факты о пользователе (могут быть неточными; тарифы, статусы и "
                "состояния проверяй инструментами):\n" + lines,
            }
        )
    for m in history:
        messages.append({"role": m["role"], "content": m["content"]})
    messages.append({"role": "user", "content": user_text})

    final_text = ""
    while runtime.steps < runtime.max_steps:
        if runtime.elapsed() > runtime.max_duration_s:
            runtime.limit = "duration"
            break
        runtime.steps += 1
        _trim(messages, runtime)

        text_parts: list[str] = []
        tool_calls: list[dict] | None = None
        call_started = time.monotonic()
        call_ttft: int | None = None
        call_retries = 0
        with tracer.start_as_current_span("llm.chat") as llm_span:
            llm_span.set_attribute("llm.model", settings.llm_model)
            llm_span.set_attribute("llm.prompt_version", settings.prompt_version)
            llm_span.set_attribute("llm.temperature", settings.llm_temperature)
            llm_span.set_attribute("llm.max_output_tokens", settings.llm_max_output_tokens)
            llm_span.set_attribute("llm.step", runtime.steps)
            call_in = call_out = 0
            async for ev in stream_chat(messages, TOOL_SCHEMAS):
                if ev["type"] == "text":
                    if call_ttft is None and ev["text"].strip():
                        call_ttft = int((time.monotonic() - call_started) * 1000)
                    text_parts.append(ev["text"])
                    yield {"type": "token", "text": ev["text"]}
                elif ev["type"] == "tool_calls":
                    tool_calls = ev["tool_calls"]
                elif ev["type"] == "retry":
                    call_retries += 1
                    runtime.retries += 1
                elif ev["type"] == "usage":
                    runtime.llm_calls += 1
                    call_in, call_out = ev["input_tokens"], ev["output_tokens"]
                    runtime.usage.add(
                        Usage(ev["input_tokens"], ev["output_tokens"], ev["cost_usd"], ev["model"])
                    )
            llm_span.set_attribute("llm.ttft_ms", call_ttft if call_ttft is not None else -1)
            llm_span.set_attribute("llm.retries", call_retries)
            llm_span.set_attribute("llm.input_tokens", call_in)
            llm_span.set_attribute("llm.output_tokens", call_out)
            llm_span.set_attribute("llm.status", "ok")

        content = "".join(text_parts).strip()
        if not tool_calls:
            final_text = content
            break

        messages.append(
            {
                "role": "assistant",
                "content": content or None,
                "tool_calls": [
                    {
                        "id": tc["id"] or f"call_{i}",
                        "type": "function",
                        "function": {"name": tc["name"], "arguments": tc["arguments"] or "{}"},
                    }
                    for i, tc in enumerate(tool_calls)
                ],
            }
        )

        stop = False
        for i, tc in enumerate(tool_calls):
            if runtime.tool_calls >= runtime.max_tool_calls:
                runtime.limit = "tool_calls"
                stop = True
                break
            if runtime.elapsed() > runtime.max_duration_s:
                runtime.limit = "duration"
                stop = True
                break
            name = tc["name"]
            raw = tc["arguments"] or "{}"
            key = (name, raw)
            runtime.repeat[key] = runtime.repeat.get(key, 0) + 1
            call_id = tc["id"] or f"call_{i}"
            if runtime.repeat[key] > runtime.max_repeated:
                runtime.limit = "repeated_tool_calls"
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": json.dumps({"error": "limit: repeated tool call"}, ensure_ascii=False),
                    }
                )
                stop = True
                break
            try:
                args = json.loads(raw)
                if not isinstance(args, dict):
                    raise ValueError("arguments must be an object")
            except Exception:  # noqa: BLE001
                args = {}
            runtime.tool_calls += 1
            tool_started = time.monotonic()
            with tracer.start_as_current_span("tool.call") as tool_span:
                tool_span.set_attribute("tool.name", name)
                tool_span.set_attribute("tool.arguments", json.dumps(args, ensure_ascii=False)[:1000])
                outcome = await executor.execute(name, args)
                tool_span.set_attribute("tool.duration_ms", int((time.monotonic() - tool_started) * 1000))
                tool_span.set_attribute("tool.ok", outcome.ok)
                if outcome.error:
                    tool_span.set_attribute("tool.error", outcome.error[:500])
            yield {
                "type": "tool",
                "name": name,
                "ok": outcome.ok,
                "error": outcome.error,
                "args": args,
            }
            for s in outcome.sources:
                runtime.sources[(s["document_id"], s["version"])] = s
            messages.append(
                {"role": "tool", "tool_call_id": call_id, "content": outcome.model_payload()}
            )
        if stop:
            break
    else:
        runtime.limit = "max_steps"

    if runtime.limit:
        final_text = (final_text + "\n\n" + _limit_message(runtime.limit)).strip()

    yield {
        "type": "final",
        "text": final_text,
        "limit": runtime.limit,
        "sources": list(runtime.sources.values()),
        "context": [
            {"role": m["role"], "content": (m.get("content") or "")[:1500]} for m in messages
        ],
        "usage": {
            "input_tokens": runtime.usage.input_tokens,
            "output_tokens": runtime.usage.output_tokens,
            "cost_usd": round(runtime.usage.cost_usd, 8),
        },
        "llm_calls": runtime.llm_calls,
        "tool_calls": runtime.tool_calls,
        "retries": runtime.retries,
        "steps": runtime.steps,
    }