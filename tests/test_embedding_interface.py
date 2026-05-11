"""
Tests for `modules.embedding_interface.EmbeddingInterface`.

Mirrors the `tests/test_llm_interface.py` style: pure construction
tests + SDK-mocked tests. No network calls.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import openai
import pytest

from config.settings import EMBEDDING_CONFIG
from modules.embedding_interface import EmbeddingInterface


def _make_openai_rate_limit_error() -> openai.RateLimitError:
    response = httpx.Response(
        status_code=429, request=httpx.Request("POST", "https://api.example/v1")
    )
    return openai.RateLimitError(
        message="rate limited",
        response=response,
        body={"error": {"type": "rate_limit_error"}},
    )


def test_embedding_config_importable_with_openai_at_1536():
    """EMBEDDING_CONFIG has the expected openai stanza at full 1536 dims."""
    assert "openai" in EMBEDDING_CONFIG
    assert EMBEDDING_CONFIG["openai"]["dimensions"] == 1536
    assert EMBEDDING_CONFIG["openai"]["default_model"] == "text-embedding-3-small"


def test_init_requires_known_provider():
    """Unknown provider raises ValueError before any client construction."""
    with pytest.raises(ValueError, match="Unsupported embedding provider"):
        EmbeddingInterface(provider="unknown_provider")


def test_init_constructs_openai_client(monkeypatch):
    """Constructor builds an OpenAI client; respects the timeout from settings.

    R4 (#P2) — pin the exact `httpx.Timeout` values so a future settings
    drift surfaces here rather than silently widening the timeout in
    production. The interface declares `_EMBED_TIMEOUT = httpx.Timeout(
    EMBEDDING_REQUEST_TIMEOUT_SECONDS, connect=EMBEDDING_CONNECT_TIMEOUT_SECONDS)`
    and passes it to `openai.OpenAI(timeout=...)`. This test confirms
    both the kwarg presence AND the values match the config module.
    """
    from config.settings import (
        EMBEDDING_CONNECT_TIMEOUT_SECONDS,
        EMBEDDING_REQUEST_TIMEOUT_SECONDS,
    )

    captured_kwargs: dict = {}

    def _fake_openai(**kwargs):
        captured_kwargs.update(kwargs)
        return MagicMock()

    monkeypatch.setattr("modules.embedding_interface.openai.OpenAI", _fake_openai)
    EmbeddingInterface(provider="openai")
    assert captured_kwargs["api_key"] == "test-openai-key"
    # timeout is an httpx.Timeout instance, not a number
    assert "timeout" in captured_kwargs
    timeout = captured_kwargs["timeout"]
    assert isinstance(timeout, httpx.Timeout)
    # CRITIQUE-r4 #8 — compare the FULL Timeout envelope (connect, read,
    # write, pool), not just two of the four dimensions. `httpx.Timeout`
    # implements __eq__ across all four components, so this single
    # assertion catches a future settings drift on any one of them. The
    # previous form only policed `read` and `connect`, leaving `write`
    # and `pool` silently free to drift.
    expected_timeout = httpx.Timeout(
        EMBEDDING_REQUEST_TIMEOUT_SECONDS,
        connect=EMBEDDING_CONNECT_TIMEOUT_SECONDS,
    )
    assert timeout == expected_timeout, (
        f"timeout drifted from EMBEDDING_*_TIMEOUT_SECONDS settings: "
        f"got {timeout!r}, expected {expected_timeout!r}"
    )
    # Belt-and-suspenders: all four dimensions match what the settings
    # specify (the equality above implies this; the attribute checks
    # are kept as a diagnostic guide for the next reader).
    assert timeout.connect == EMBEDDING_CONNECT_TIMEOUT_SECONDS
    assert timeout.read == EMBEDDING_REQUEST_TIMEOUT_SECONDS
    assert timeout.write == EMBEDDING_REQUEST_TIMEOUT_SECONDS
    assert timeout.pool == EMBEDDING_REQUEST_TIMEOUT_SECONDS


def test_embed_empty_list_returns_empty_no_api_call(monkeypatch):
    """Empty input skips the API call entirely."""
    fake_client = MagicMock()
    monkeypatch.setattr(
        "modules.embedding_interface.openai.OpenAI", lambda **_kw: fake_client
    )
    ei = EmbeddingInterface(provider="openai")
    assert ei.embed([]) == []
    fake_client.embeddings.create.assert_not_called()


def test_embed_returns_vectors_in_order(monkeypatch):
    """Embed returns a list of float-lists in input order."""
    fake_client = MagicMock()
    fake_client.embeddings.create.return_value = MagicMock(
        data=[
            MagicMock(embedding=[0.1, 0.2, 0.3]),
            MagicMock(embedding=[0.4, 0.5, 0.6]),
        ]
    )
    monkeypatch.setattr(
        "modules.embedding_interface.openai.OpenAI", lambda **_kw: fake_client
    )
    ei = EmbeddingInterface(provider="openai")
    result = ei.embed(["hello", "world"])
    assert result == [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]]
    # Shape preservation — the interface must round-trip the SDK's per-vector
    # length unchanged. The mocked vectors here are 3-dim for brevity;
    # `test_embed_contract_dim_matches_config` below pins the 1536-dim
    # production contract.
    assert all(len(v) == 3 for v in result)
    fake_client.embeddings.create.assert_called_once()
    kwargs = fake_client.embeddings.create.call_args.kwargs
    assert kwargs["input"] == ["hello", "world"]
    assert kwargs["dimensions"] == 1536
    assert kwargs["model"] == "text-embedding-3-small"


def test_embed_contract_dim_matches_config(monkeypatch):
    """The dim of returned vectors matches `EMBEDDING_CONFIG['openai']['dimensions']`.

    CRITIQUE-r0.md finding #6 — without this test, a future SDK change
    or wrong-dim swap (e.g. Voyage at 1024) writing wrong-dim vectors
    into the `chunk_embeddings` virtual table would only surface at
    the DB layer with a confusing dim-mismatch error.
    """
    fake_client = MagicMock()
    fake_client.embeddings.create.return_value = MagicMock(
        data=[MagicMock(embedding=[0.1] * 1536)]
    )
    monkeypatch.setattr(
        "modules.embedding_interface.openai.OpenAI", lambda **_kw: fake_client
    )
    ei = EmbeddingInterface(provider="openai")
    result = ei.embed(["the production-shaped call"])
    assert len(result) == 1
    assert len(result[0]) == EMBEDDING_CONFIG["openai"]["dimensions"]
    # Belt + suspenders against config drift: pin the v1 literal.
    assert len(result[0]) == 1536


def test_embed_retries_on_rate_limit_then_success(monkeypatch):
    """Transient rate-limit retries; second call succeeds via _RETRY_EMBED."""
    fake_client = MagicMock()
    err = _make_openai_rate_limit_error()
    fake_client.embeddings.create.side_effect = [
        err,
        MagicMock(data=[MagicMock(embedding=[0.1] * 3)]),
    ]
    monkeypatch.setattr(
        "modules.embedding_interface.openai.OpenAI", lambda **_kw: fake_client
    )
    ei = EmbeddingInterface(provider="openai")
    result = ei.embed(["one"])
    assert result == [[0.1, 0.1, 0.1]]
    assert fake_client.embeddings.create.call_count == 2


def test_embed_propagates_auth_error_without_retry(monkeypatch):
    """Permanent errors (e.g. auth) propagate without retry."""
    fake_client = MagicMock()
    response = httpx.Response(
        status_code=401, request=httpx.Request("POST", "https://api.example/v1")
    )
    fake_client.embeddings.create.side_effect = openai.AuthenticationError(
        message="bad key", response=response, body={}
    )
    monkeypatch.setattr(
        "modules.embedding_interface.openai.OpenAI", lambda **_kw: fake_client
    )
    ei = EmbeddingInterface(provider="openai")
    with pytest.raises(openai.AuthenticationError):
        ei.embed(["x"])
    # Single attempt — AuthenticationError is not in _RETRY_EMBED's set.
    assert fake_client.embeddings.create.call_count == 1
