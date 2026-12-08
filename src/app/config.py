import os
from dataclasses import dataclass
from pathlib import Path

import yaml


def _tokens(raw: str | None) -> dict[str, str]:
    raw = raw or "token-alice=alice,token-anton=anton,token-olga=olga,token-boris=boris"
    out: dict[str, str] = {}
    for part in raw.split(","):
        part = part.strip()
        if not part or "=" not in part:
            continue
        token, user = part.split("=", 1)
        out[token.strip()] = user.strip()
    return out


@dataclass(frozen=True)
class Settings:
    config_version: str
    database_url: str
    domain_base_url: str
    domain_tokens: dict[str, str]
    deepseek_api_key: str
    llm_base_url: str
    llm_model: str
    llm_temperature: float
    llm_max_output_tokens: int
    llm_timeout_s: float
    llm_max_retries: int
    usd_in: float
    usd_out: float
    prompt_version: str
    max_steps: int
    max_tool_calls: int
    max_repeated_tool_calls: int
    max_input_tokens: int
    max_total_duration_s: float
    top_k: int
    min_score: float
    chunk_chars: int
    chunk_overlap: int
    index_version: int
    memory_top_k: int
    memory_min_score: float
    embedding_base_url: str
    embedding_model: str
    embedding_dim: int
    domain_timeout_s: float
    query_expansion: str | None


def load_settings() -> Settings:
    path = os.environ.get("APP_CONFIG", "config/baseline.yaml")
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    llm, agent, retr, mem, emb, dom = (
        raw["llm"], raw["agent"], raw["retrieval"], raw["memory"], raw["embedding"], raw["domain"]
    )
    budget = agent.get("budget", {})
    return Settings(
        config_version=raw["version"],
        database_url=os.environ["APP_DATABASE_URL"],
        domain_base_url=os.environ.get("DOMAIN_BASE_URL", "http://127.0.0.1:18001"),
        domain_tokens=_tokens(os.environ.get("DOMAIN_TOKENS")),
        deepseek_api_key=os.environ.get("DEEPSEEK_API_KEY", ""),
        llm_base_url=os.environ.get("DEEPSEEK_BASE_URL", llm["base_url"]),
        llm_model=llm["model"],
        llm_temperature=float(llm["temperature"]),
        llm_max_output_tokens=int(llm["max_output_tokens"]),
        llm_timeout_s=float(llm["timeout_s"]),
        llm_max_retries=int(llm["max_retries"]),
        usd_in=float(llm["usd_per_1m_input"]),
        usd_out=float(llm["usd_per_1m_output"]),
        prompt_version=agent["prompt_version"],
        max_steps=int(agent["max_steps"]),
        max_tool_calls=int(agent["max_tool_calls"]),
        max_repeated_tool_calls=int(agent["max_repeated_tool_calls"]),
        max_input_tokens=int(budget.get("max_input_tokens", 12000)),
        max_total_duration_s=float(budget.get("max_total_duration_s", 90)),
        top_k=int(retr["top_k"]),
        min_score=float(retr["min_score"]),
        chunk_chars=int(retr["chunk_chars"]),
        chunk_overlap=int(retr["chunk_overlap"]),
        index_version=int(retr["index_version"]),
        memory_top_k=int(mem["top_k"]),
        memory_min_score=float(mem["min_score"]),
        embedding_base_url=os.environ.get("EMBEDDING_BASE_URL", emb["base_url"]),
        embedding_model=os.environ.get("EMBEDDING_MODEL", emb["model"]),
        embedding_dim=int(emb["dim"]),
        domain_timeout_s=float(dom["request_timeout_s"]),
        query_expansion=retr.get("query_expansion"),
    )


settings = load_settings()
