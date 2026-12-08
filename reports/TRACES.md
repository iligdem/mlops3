# Трассы

Снято: 2026-12-08 14:25:34

| сценарий | request_id | trace_id | state | limit |
|---|---|---|---|---|
| normal | f9a9d3d5-e865-44e4-a698-788437eb276f | `32697ff4b5f67126b6a7344c3f01b956` | completed | None |
| multitool | 702c26d0-5cf5-4daf-8eca-c66eaf3a27df | `aacec96179e62039b47ed57595447afd` | completed | None |
| error | 1e749c6d-cd2f-4035-987e-b2560c61b26c | `5d551740c81116edfdf3ea50ec2508ba` | failed | None |
| limit | 8887bd9a-5d60-4753-959a-31a1285e52ee | `990b4d23b7a4d23ef5e26161496875e6` | completed | repeated_tool_calls |
| cancel | 7a8086fd-3a60-4dba-879e-3844bf4a24b0 | `5ff7f936b3585a35b0212bb83bf1c1c2` | cancelled | None |

## normal — `32697ff4b5f67126b6a7344c3f01b956`

| span | key attrs |
|---|---|
| llm.chat | {"llm.input_tokens": 40, "llm.max_output_tokens": 1000, "llm.model": "deepseek-chat", "llm.output_tokens": 12, "llm.prompt_version": "baseline/v1", "llm.retries": 0, "llm.status": "ok", "llm.step": 1, "llm.temperature": 0.2, "llm.ttft_ms": -1} |
| memory.recall | {} |
| tool.call | {"tool.arguments": "{}", "tool.duration_ms": 2, "tool.name": "get_account", "tool.ok": true} |
| llm.chat | {"llm.input_tokens": 40, "llm.max_output_tokens": 1000, "llm.model": "deepseek-chat", "llm.output_tokens": 12, "llm.prompt_version": "baseline/v1", "llm.retries": 0, "llm.status": "ok", "llm.step": 2, "llm.temperature": 0.2, "llm.ttft_ms": 9} |
| chat.request | {"config.version": "baseline"} |

## multitool — `aacec96179e62039b47ed57595447afd`

| span | key attrs |
|---|---|
| llm.chat | {"llm.input_tokens": 40, "llm.max_output_tokens": 1000, "llm.model": "deepseek-chat", "llm.output_tokens": 12, "llm.prompt_version": "baseline/v1", "llm.retries": 0, "llm.status": "ok", "llm.step": 2, "llm.temperature": 0.2, "llm.ttft_ms": -1} |
| tool.call | {"tool.arguments": "{}", "tool.duration_ms": 4, "tool.name": "get_account", "tool.ok": true} |
| llm.chat | {"llm.input_tokens": 40, "llm.max_output_tokens": 1000, "llm.model": "deepseek-chat", "llm.output_tokens": 12, "llm.prompt_version": "baseline/v1", "llm.retries": 0, "llm.status": "ok", "llm.step": 1, "llm.temperature": 0.2, "llm.ttft_ms": -1} |
| memory.recall | {} |
| tool.call | {"tool.arguments": "{\"query\": \"Есть ли сейчас проблема с загрузкой? И какой у нас тариф?\"}", "tool.duration_ms": 85, "tool.name": "search_knowledge", "tool.ok": true} |
| llm.chat | {"llm.input_tokens": 40, "llm.max_output_tokens": 1000, "llm.model": "deepseek-chat", "llm.output_tokens": 12, "llm.prompt_version": "baseline/v1", "llm.retries": 0, "llm.status": "ok", "llm.step": 3, "llm.temperature": 0.2, "llm.ttft_ms": 13} |
| chat.request | {"config.version": "baseline"} |

## error — `5d551740c81116edfdf3ea50ec2508ba`

| span | key attrs |
|---|---|
| chat.request | {"config.version": "baseline"} |
| memory.recall | {} |
| llm.chat | {"llm.max_output_tokens": 1000, "llm.model": "deepseek-chat", "llm.prompt_version": "baseline/v1", "llm.step": 1, "llm.temperature": 0.2} |

## limit — `990b4d23b7a4d23ef5e26161496875e6`

| span | key attrs |
|---|---|
| memory.recall | {} |
| llm.chat | {"llm.input_tokens": 40, "llm.max_output_tokens": 1000, "llm.model": "deepseek-chat", "llm.output_tokens": 12, "llm.prompt_version": "baseline/v1", "llm.retries": 0, "llm.status": "ok", "llm.step": 1, "llm.temperature": 0.2, "llm.ttft_ms": -1} |
| llm.chat | {"llm.input_tokens": 40, "llm.max_output_tokens": 1000, "llm.model": "deepseek-chat", "llm.output_tokens": 12, "llm.prompt_version": "baseline/v1", "llm.retries": 0, "llm.status": "ok", "llm.step": 2, "llm.temperature": 0.2, "llm.ttft_ms": -1} |
| llm.chat | {"llm.input_tokens": 40, "llm.max_output_tokens": 1000, "llm.model": "deepseek-chat", "llm.output_tokens": 12, "llm.prompt_version": "baseline/v1", "llm.retries": 0, "llm.status": "ok", "llm.step": 3, "llm.temperature": 0.2, "llm.ttft_ms": -1} |
| tool.call | {"tool.arguments": "{}", "tool.duration_ms": 2, "tool.name": "get_account", "tool.ok": true} |
| chat.request | {"agent.limit": "repeated_tool_calls", "config.version": "baseline"} |
| tool.call | {"tool.arguments": "{}", "tool.duration_ms": 2, "tool.name": "get_account", "tool.ok": true} |

## cancel — `5ff7f936b3585a35b0212bb83bf1c1c2`

| span | key attrs |
|---|---|
| memory.recall | {} |
| chat.request | {"config.version": "baseline"} |
