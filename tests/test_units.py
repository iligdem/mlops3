"""Unit tests: no network, no database, no paid calls."""

import json

import pytest

from app.context import UserContext
from app.llm import estimate_tokens, parse_tool_arguments
from app.proposals import content_hash
from app.retrieval import chunk_text
from app.tools import ToolExecutor


def test_chunk_text_covers_content_and_respects_size():
    text = "Первый абзац про лимиты. " * 40
    chunks = chunk_text(text, size=200, overlap=20)
    assert chunks
    assert all(len(c) <= 260 for c in chunks)
    joined = " ".join(chunks)
    assert "лимиты" in joined


def test_chunk_text_empty():
    assert chunk_text("   ", 100, 10) == []


def test_content_hash_is_stable_and_content_sensitive():
    a = content_hash("upload", "Тема", "Описание", "P2")
    b = content_hash("upload", "Тема", "Описание", "P2")
    c = content_hash("upload", "Тема", "Другое", "P2")
    assert a == b != c


def test_estimate_tokens_scales_with_length():
    assert estimate_tokens("") >= 1
    assert estimate_tokens("a" * 350) > estimate_tokens("a" * 35)


def test_parse_tool_arguments():
    assert parse_tool_arguments('{"a": 1}') == {"a": 1}
    with pytest.raises(Exception):
        parse_tool_arguments("[1,2]")


def _executor() -> ToolExecutor:
    ctx = UserContext(user_id="alice", tenant_id="aurora", role="user", domain_token="token-alice")
    return ToolExecutor(None, None, None, ctx, "00000000-0000-0000-0000-000000000000")


def test_validate_rejects_unknown_tool():
    with pytest.raises(ValueError):
        _executor()._validate("drop_database", {})


def test_validate_rejects_foreign_identity_arguments():
    with pytest.raises(ValueError):
        _executor()._validate("get_account", {"tenant_id": "borealis"})


def test_validate_rejects_bad_service_and_priority():
    with pytest.raises(ValueError):
        _executor()._validate("get_service_status", {"service_id": "unknown"})
    with pytest.raises(ValueError):
        _executor()._validate(
            "create_proposal",
            {"service_id": "upload", "subject": "s", "description": "d", "priority": "P9"},
        )


def test_validate_accepts_valid_calls():
    _executor()._validate("search_knowledge", {"query": "лимит файла"})
    _executor()._validate("get_ticket", {"ticket_id": "T100"})
    _executor()._validate(
        "create_proposal",
        {"service_id": "upload", "subject": "s", "description": "d", "priority": "P2"},
    )


def test_validate_rejects_bad_ticket_id():
    with pytest.raises(ValueError):
        _executor()._validate("get_ticket", {"ticket_id": "T200; DROP TABLE"})
