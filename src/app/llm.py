"""DeepSeek (OpenAI-compatible) streaming client with tool calling, retries and cost.

Streaming contract: async generator yields events
  {"type":"text","text":...}
  {"type":"tool_calls","tool_calls":[...]}
  {"type":"usage","input_tokens":..,"output_tokens":..,"cost_usd":..,"model":..}
Raises LLMError(kind=...) on unrecoverable failure or exhausted retries.
"""

import asyncio
import json
from dataclasses import dataclass
from typing import AsyncIterator

import openai
from openai import AsyncOpenAI

from .config import settings


class LLMError(Exception):
    def __init__(self, kind: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    model: str = ""

    def add(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cost_usd += other.cost_usd


def estimate_tokens(text: str) -> int:
    """Cheap, documented estimate: ~3.5 chars/token for mixed Russian/English."""
    return max(1, int(len(text) / 3.5))


def make_client() -> AsyncOpenAI:
    return AsyncOpenAI(
        api_key=settings.deepseek_api_key or "missing-key",
        base_url=settings.llm_base_url,
        timeout=settings.llm_timeout_s,
        max_retries=0,
    )


def _classify(exc: Exception) -> LLMError:
    if isinstance(exc, openai.RateLimitError):
        return LLMError("rate_limit", str(exc), retryable=True)
    if isinstance(exc, openai.APITimeoutError):
        return LLMError("timeout", str(exc), retryable=True)
    if isinstance(exc, openai.APIConnectionError):
        return LLMError("connection", str(exc), retryable=True)
    if isinstance(exc, openai.InternalServerError):
        return LLMError("server", str(exc), retryable=True)
    if isinstance(exc, openai.BadRequestError):
        return LLMError("bad_request", str(exc), retryable=False)
    return LLMError("unknown", str(exc), retryable=False)


async def stream_chat(
    messages: list[dict],
    tools: list[dict] | None,
    *,
    max_output_tokens: int | None = None,
) -> AsyncIterator[dict]:
    client = make_client()
    params = {
        "model": settings.llm_model,
        "messages": messages,
        "temperature": settings.llm_temperature,
        "max_tokens": max_output_tokens or settings.llm_max_output_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if tools:
        params["tools"] = tools
        params["tool_choice"] = "auto"

    last_error: LLMError | None = None
    for attempt in range(settings.llm_max_retries + 1):
        try:
            stream = await client.chat.completions.create(**params)
            tool_buf: dict[int, dict] = {}
            usage = Usage(model=settings.llm_model)
            async for chunk in stream:
                if getattr(chunk, "usage", None):
                    usage.input_tokens = chunk.usage.prompt_tokens or 0
                    usage.output_tokens = chunk.usage.completion_tokens or 0
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if delta and delta.content:
                    yield {"type": "text", "text": delta.content}
                for tc in (delta.tool_calls if delta else None) or []:
                    slot = tool_buf.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                    if tc.id:
                        slot["id"] = tc.id
                    if tc.function and tc.function.name:
                        slot["name"] = tc.function.name
                    if tc.function and tc.function.arguments:
                        slot["arguments"] += tc.function.arguments
            if tool_buf:
                yield {"type": "tool_calls", "tool_calls": [tool_buf[i] for i in sorted(tool_buf)]}
            usage.cost_usd = (
                usage.input_tokens / 1_000_000 * settings.usd_in
                + usage.output_tokens / 1_000_000 * settings.usd_out
            )
            yield {
                "type": "usage",
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cost_usd": round(usage.cost_usd, 8),
                "model": usage.model,
            }
            return
        except LLMError:
            raise
        except Exception as exc:  # noqa: BLE001
            err = _classify(exc)
            last_error = err
            if not err.retryable or attempt >= settings.llm_max_retries:
                raise err from exc
            yield {"type": "retry", "attempt": attempt + 1, "kind": err.kind}
            await asyncio.sleep(min(2 ** attempt, 8))
    if last_error:
        raise last_error


def parse_tool_arguments(raw: str) -> dict:
    try:
        value = json.loads(raw or "{}")
        if not isinstance(value, dict):
            raise ValueError("tool arguments must be a JSON object")
        return value
    except Exception as exc:  # noqa: BLE001
        raise LLMError("bad_tool_arguments", f"invalid tool arguments: {exc}") from exc
