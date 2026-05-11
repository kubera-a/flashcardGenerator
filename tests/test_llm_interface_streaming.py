"""
Tests for `LLMInterface.stream_generate_completion`.

Covers the pre-stream-retry-only contract documented on the method:

  - **Happy path**: an async stream yields text chunks in order.
  - **Pre-stream retry**: a transient error on stream open (rate limit,
    connect error) is retried via ``_RETRY_LLM``; the second open
    succeeds and yields normally.
  - **Mid-stream error**: an error raised *after* the first chunk is
    yielded propagates to the caller and is **NOT** retried — proving
    the retry boundary lives at stream-open time, not on the generator
    as a whole.

Both providers (anthropic, openai) are exercised. The SDK clients are
replaced with `AsyncMock`s; no network call is ever made.

Patching philosophy (mirrors the sync tests + tests/conftest.py
"patch where the name is used" note): we patch
``modules.llm_interface.AsyncAnthropic`` and
``modules.llm_interface.openai.AsyncOpenAI`` — those are the bindings
the implementation actually reads.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import anthropic
import httpx
import openai
import pytest

from modules.llm_interface import LLMInterface

# ---------- helpers ----------


def _make_anthropic_rate_limit_error() -> anthropic.RateLimitError:
    """Build a RateLimitError the SDK would actually raise.

    The constructor signature requires `message`, `response`, `body`.
    """
    response = httpx.Response(
        status_code=429, request=httpx.Request("POST", "https://api.example/v1")
    )
    return anthropic.RateLimitError(
        message="rate limited",
        response=response,
        body={"error": {"type": "rate_limit_error"}},
    )


def _make_openai_rate_limit_error() -> openai.RateLimitError:
    response = httpx.Response(
        status_code=429, request=httpx.Request("POST", "https://api.example/v1")
    )
    return openai.RateLimitError(
        message="rate limited",
        response=response,
        body={"error": {"type": "rate_limit_error"}},
    )


class _FakeAnthropicStream:
    """Stand-in for `AsyncMessageStream` — supports async-context + text_stream."""

    def __init__(self, chunks: list[str], mid_stream_exc: Exception | None = None):
        self._chunks = chunks
        self._mid_stream_exc = mid_stream_exc

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, exc_tb):
        return None

    @property
    def text_stream(self):
        async def gen():
            for i, c in enumerate(self._chunks):
                if i == 1 and self._mid_stream_exc is not None:
                    raise self._mid_stream_exc
                yield c

        return gen()


class _FakeOpenAIChunk:
    """Stand-in for one OpenAI streamed chunk."""

    def __init__(self, content: str | None):
        delta = MagicMock()
        delta.content = content
        choice = MagicMock()
        choice.delta = delta
        self.choices = [choice]


class _FakeOpenAIStream:
    """Stand-in for `AsyncStream[ChatCompletionChunk]`."""

    def __init__(self, contents: list[str | None], mid_stream_exc: Exception | None = None):
        self._contents = contents
        self._mid_stream_exc = mid_stream_exc

    def __aiter__(self):
        async def gen():
            for i, c in enumerate(self._contents):
                if i == 1 and self._mid_stream_exc is not None:
                    raise self._mid_stream_exc
                yield _FakeOpenAIChunk(c)

        return gen()


# ---------- Anthropic streaming ----------


async def test_anthropic_stream_happy_path(monkeypatch):
    """Streaming yields the SDK's text deltas in order."""
    fake_client = MagicMock()
    # client.messages.stream() returns a context manager (sync call returning
    # the manager; manager's __aenter__ does the HTTP work). We model it as a
    # sync MagicMock returning our fake stream which IS the async-context.
    fake_client.messages.stream = MagicMock(
        return_value=_FakeAnthropicStream(["hello", " ", "world"])
    )
    monkeypatch.setattr(
        "modules.llm_interface.AsyncAnthropic", lambda **_kwargs: fake_client
    )

    llm = LLMInterface(provider="anthropic")
    chunks = [c async for c in llm.stream_generate_completion("hi")]

    assert chunks == ["hello", " ", "world"]
    fake_client.messages.stream.assert_called_once()


async def test_anthropic_stream_pre_stream_retry_then_success(monkeypatch):
    """A rate-limit on stream-open is retried via ``_RETRY_LLM``; second open succeeds."""
    fake_client = MagicMock()
    err = _make_anthropic_rate_limit_error()
    # First call raises; second returns the fake stream.
    fake_client.messages.stream = MagicMock(
        side_effect=[err, _FakeAnthropicStream(["ok"])]
    )
    monkeypatch.setattr(
        "modules.llm_interface.AsyncAnthropic", lambda **_kwargs: fake_client
    )

    llm = LLMInterface(provider="anthropic")
    chunks = [c async for c in llm.stream_generate_completion("hi")]

    assert chunks == ["ok"]
    assert fake_client.messages.stream.call_count == 2


async def test_anthropic_mid_stream_error_propagates_without_retry(monkeypatch):
    """A mid-stream error surfaces to the caller — NOT retried.

    Proves the retry boundary is at stream-open time only. If the
    generator-as-a-whole were retried, we'd see the stream called again
    and the test would observe the partial-emission twice.
    """
    fake_client = MagicMock()
    mid_err = _make_anthropic_rate_limit_error()
    fake_client.messages.stream = MagicMock(
        return_value=_FakeAnthropicStream(["partial", "never-seen"], mid_stream_exc=mid_err)
    )
    monkeypatch.setattr(
        "modules.llm_interface.AsyncAnthropic", lambda **_kwargs: fake_client
    )

    llm = LLMInterface(provider="anthropic")
    collected: list[str] = []
    with pytest.raises(anthropic.RateLimitError):
        async for c in llm.stream_generate_completion("hi"):
            collected.append(c)

    # First chunk emitted before the failure on the second yield attempt.
    assert collected == ["partial"]
    # Stream was opened exactly once — no retry on mid-stream error.
    assert fake_client.messages.stream.call_count == 1


# ---------- OpenAI streaming ----------


async def test_openai_stream_happy_path(monkeypatch):
    """OpenAI delta.content chunks yield as strings; None deltas are skipped."""
    fake_client = MagicMock()
    fake_client.chat.completions.create = AsyncMock(
        return_value=_FakeOpenAIStream(["Hello", None, ", world"])
    )
    monkeypatch.setattr(
        "modules.llm_interface.openai.AsyncOpenAI", lambda **_kwargs: fake_client
    )

    llm = LLMInterface(provider="openai")
    chunks = [c async for c in llm.stream_generate_completion("hi")]

    # None content (e.g., role-only delta or finish_reason chunk) is skipped.
    assert chunks == ["Hello", ", world"]
    fake_client.chat.completions.create.assert_called_once()
    # Verify stream=True was passed.
    assert fake_client.chat.completions.create.call_args.kwargs["stream"] is True


async def test_openai_stream_pre_stream_retry_then_success(monkeypatch):
    """Rate-limit on the open `create(stream=True)` retries; second call succeeds."""
    fake_client = MagicMock()
    err = _make_openai_rate_limit_error()
    fake_client.chat.completions.create = AsyncMock(
        side_effect=[err, _FakeOpenAIStream(["ok"])]
    )
    monkeypatch.setattr(
        "modules.llm_interface.openai.AsyncOpenAI", lambda **_kwargs: fake_client
    )

    llm = LLMInterface(provider="openai")
    chunks = [c async for c in llm.stream_generate_completion("hi")]

    assert chunks == ["ok"]
    assert fake_client.chat.completions.create.call_count == 2


async def test_openai_mid_stream_error_propagates_without_retry(monkeypatch):
    """OpenAI mid-stream error surfaces — not retried."""
    fake_client = MagicMock()
    mid_err = _make_openai_rate_limit_error()
    fake_client.chat.completions.create = AsyncMock(
        return_value=_FakeOpenAIStream(["partial", "never-seen"], mid_stream_exc=mid_err)
    )
    monkeypatch.setattr(
        "modules.llm_interface.openai.AsyncOpenAI", lambda **_kwargs: fake_client
    )

    llm = LLMInterface(provider="openai")
    collected: list[str] = []
    with pytest.raises(openai.RateLimitError):
        async for c in llm.stream_generate_completion("hi"):
            collected.append(c)

    assert collected == ["partial"]
    # Single open — no whole-generator retry.
    assert fake_client.chat.completions.create.call_count == 1


# ---------- contract sanity ----------


async def test_stream_unsupported_provider_raises(monkeypatch):
    """Same provider validation as the sync path."""
    llm = LLMInterface(provider="openai")
    llm.provider = "unknown"
    with pytest.raises(ValueError, match="Unsupported LLM provider"):
        async for _ in llm.stream_generate_completion("hi"):
            pass
