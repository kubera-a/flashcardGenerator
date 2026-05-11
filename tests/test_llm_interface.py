"""
Tests for `modules.llm_interface`.

Two layers:

  1. Pure-function tests for `_extract_json_from_response` — these are
     the M2 lock-in tests for the multi-fence bug fix. They do not
     instantiate `LLMInterface`, do not need API keys, and do not mock
     anything. Fast and cheap.

  2. SDK-mocked tests for `LLMInterface` — these construct the class,
     call `_call_anthropic` / `_call_openai` / `generate_from_pdf` /
     `generate_structured_from_markdown`, and verify the routing,
     retry-on-rate-limit, and error-propagation paths. They rely on
     the `mock_anthropic_client` and `mock_openai_client` fixtures
     from `tests/conftest.py` to swap the SDK constructors with
     MagicMocks; no real network call is ever made.
"""

import json
from unittest.mock import MagicMock

import anthropic
import openai
import pytest
from anthropic._exceptions import OverloadedError as _AnthropicOverloadedError

from modules.llm_interface import LLMInterface, _extract_json_from_response


def test_bare_json_loads_directly():
    """A response that is already valid JSON parses without fence-stripping."""
    response = '{"a": 1, "b": "two"}'
    result = _extract_json_from_response(response)
    assert result == {"a": 1, "b": "two"}


def test_fenced_json_strips_fences():
    """A response wrapped in ```json ... ``` markers parses correctly."""
    response = '```json\n{"key": "value", "n": 42}\n```'
    result = _extract_json_from_response(response)
    assert result == {"key": "value", "n": 42}


def test_fenced_json_without_language_tag():
    """A response wrapped in plain ``` ... ``` (no `json` tag) also parses."""
    response = '```\n{"key": "value"}\n```'
    result = _extract_json_from_response(response)
    assert result == {"key": "value"}


def test_multi_fence_returns_first_block_not_truncation():
    """
    Bug-fix lock-in: a response containing TWO ```json fences must return
    the content of the FIRST fenced block.

    Old code path (`response.split("```json")[1]`) would return the segment
    between the first and second `\\`\\`\\`json` markers, then
    `rsplit("```", 1)[0]` would chop the last `\\`\\`\\``, producing a
    string like `\\n{"primary": true, "id": 1}\\n\\nAnd here is...\\n`
    which `json.loads` then fails on. Net effect: the JSON-prompt-retry
    loop kicks in and burns budget.

    New code: non-greedy regex match returns just the first complete
    fenced block. Net effect: correct first-pass parse.
    """
    response = (
        "Here is the corrected response:\n"
        "```json\n"
        '{"primary": true, "id": 1}\n'
        "```\n"
        "\n"
        "And here is an example of an alternative phrasing:\n"
        "```json\n"
        '{"primary": false, "id": 2}\n'
        "```\n"
    )
    result = _extract_json_from_response(response)
    assert result == {"primary": True, "id": 1}


def test_starts_with_fence_and_has_inner_fence():
    """
    Bug-fix lock-in: response starts with ```json AND has another ```json
    later in the response (e.g. inside an explanation). Old code did
    `split("```json")[1]` which dropped everything after the first match,
    typically corrupting the JSON if the FIRST block was the real one.
    New code returns the first block correctly.
    """
    response = (
        "```json\n"
        '{"answer": 42}\n'
        "```\n"
        "Note: this format is similar to ```json examples elsewhere.\n"
    )
    result = _extract_json_from_response(response)
    assert result == {"answer": 42}


def test_outermost_brace_fallback_for_prose_wrapped_json():
    """If JSON is buried in prose without fences, outermost {...} is found."""
    response = 'Here is the response: {"x": 1, "y": 2} hope that helps!'
    result = _extract_json_from_response(response)
    assert result == {"x": 1, "y": 2}


def test_no_json_raises_json_decode_error():
    """A response with no JSON at all raises JSONDecodeError, not silent wrong-data."""
    response = "Sorry, I cannot answer that question."
    with pytest.raises(json.JSONDecodeError):
        _extract_json_from_response(response)


def test_outermost_brace_fallback_fails_on_multiple_brace_groups():
    """Heuristic-limit lock-in: when prose contains brace-shaped fake JSON
    plus real JSON, the find-first-{ + rfind-} span captures both groups
    plus the prose between them, producing invalid JSON. The function
    correctly raises rather than silently picking the wrong group.

    This test pins the failure mode so a future "smarter fallback"
    refactor (balanced-brace tokenisation, multiple-pass parsing) has
    a concrete witness it has to update.
    """
    response = 'Bad shape: {x: 1}. Real answer: {"x": 1}'
    with pytest.raises(json.JSONDecodeError):
        _extract_json_from_response(response)


def test_strips_surrounding_whitespace():
    """Leading/trailing whitespace doesn't break the bare-load path."""
    response = '   \n\n  {"a": 1}  \n  '
    result = _extract_json_from_response(response)
    assert result == {"a": 1}


def test_nested_objects_parse_correctly():
    """Realistic flashcard-shaped JSON with nesting parses end-to-end."""
    response = (
        "```json\n"
        "{\n"
        '  "cards": [\n'
        '    {"front": "Q1", "back": "A1", "tags": ["tag1", "tag2"]},\n'
        '    {"front": "Q2", "back": "A2", "tags": []}\n'
        "  ],\n"
        '  "count": 2\n'
        "}\n"
        "```\n"
    )
    result = _extract_json_from_response(response)
    assert result["count"] == 2
    assert len(result["cards"]) == 2
    assert result["cards"][0]["front"] == "Q1"


# ----------------------------------------------------------------------
# `LLMInterface` SDK-mocked tests
# ----------------------------------------------------------------------
#
# These tests construct `LLMInterface(provider=...)` and exercise the
# `_call_*` and `generate_*` methods. Each test uses one of two fixtures
# from conftest.py:
#
#   - `mock_anthropic_client`: replaces `modules.llm_interface.Anthropic`
#     with a factory that returns a `MagicMock` shaped like the real
#     Anthropic client. Tests adjust `messages.create.return_value` or
#     `messages.create.side_effect` as needed.
#   - `mock_openai_client`: same idea for `modules.llm_interface.openai.OpenAI`.
#     Tests adjust `chat.completions.create` similarly.
#
# The autouse `no_real_sleep` fixture guarantees that tenacity's
# exponential-backoff waits don't actually fire, so retry-path tests
# complete in milliseconds.


# ---- _call_anthropic ----


def test_call_anthropic_happy_path(mock_anthropic_client):
    """A single successful call returns the response text."""
    mock_anthropic_client.messages.create.return_value = MagicMock(
        content=[MagicMock(text="anthropic response text")]
    )
    llm = LLMInterface(provider="anthropic")
    result = llm._call_anthropic("user prompt", "system prompt")
    assert result == "anthropic response text"
    mock_anthropic_client.messages.create.assert_called_once()


def test_call_anthropic_retries_on_rate_limit_then_succeeds(mock_anthropic_client):
    """A `RateLimitError` raised once is retried; the second response succeeds."""
    mock_anthropic_client.messages.create.side_effect = [
        anthropic.RateLimitError(
            message="rate limit",
            response=MagicMock(status_code=429),
            body=None,
        ),
        MagicMock(content=[MagicMock(text="recovered")]),
    ]
    llm = LLMInterface(provider="anthropic")
    result = llm._call_anthropic("u", "s")
    assert result == "recovered"
    assert mock_anthropic_client.messages.create.call_count == 2


def test_call_anthropic_retries_on_connection_error(mock_anthropic_client):
    """`APIConnectionError` is in the retry whitelist; one retry recovers."""
    mock_anthropic_client.messages.create.side_effect = [
        anthropic.APIConnectionError(request=MagicMock()),
        MagicMock(content=[MagicMock(text="ok")]),
    ]
    llm = LLMInterface(provider="anthropic")
    assert llm._call_anthropic("u", "s") == "ok"
    assert mock_anthropic_client.messages.create.call_count == 2


def test_call_anthropic_retries_on_overloaded_error(mock_anthropic_client):
    """``OverloadedError`` (HTTP 529, server-overload) is a sibling of
    ``InternalServerError`` in the SDK MRO — not a subclass — so it must
    be listed explicitly in the retry tuple. This test pins that contract:
    a one-shot ``OverloadedError`` is retried and recovered, exactly like
    a one-shot ``RateLimitError``.
    """
    mock_anthropic_client.messages.create.side_effect = [
        _AnthropicOverloadedError(
            message="overloaded",
            response=MagicMock(status_code=529),
            body=None,
        ),
        MagicMock(content=[MagicMock(text="recovered after overload")]),
    ]
    llm = LLMInterface(provider="anthropic")
    result = llm._call_anthropic("u", "s")
    assert result == "recovered after overload"
    assert mock_anthropic_client.messages.create.call_count == 2


def test_call_anthropic_retries_on_internal_server_error(mock_anthropic_client):
    """``InternalServerError`` (HTTP 5xx) is in the retry whitelist;
    a one-shot 5xx is retried and recovered. Distinct from
    ``OverloadedError`` (a sibling under ``APIStatusError``) so this
    test guards against the easy refactor mistake of collapsing the two.
    """
    mock_anthropic_client.messages.create.side_effect = [
        anthropic.InternalServerError(
            message="server error",
            response=MagicMock(status_code=500),
            body=None,
        ),
        MagicMock(content=[MagicMock(text="recovered after 5xx")]),
    ]
    llm = LLMInterface(provider="anthropic")
    result = llm._call_anthropic("u", "s")
    assert result == "recovered after 5xx"
    assert mock_anthropic_client.messages.create.call_count == 2


def test_call_anthropic_does_not_retry_on_bad_request(mock_anthropic_client):
    """``BadRequestError`` (HTTP 400) is a permanent error — it means the
    caller sent a malformed payload (e.g. a model id that doesn't exist,
    a token count exceeding the model's window, a malformed content block).
    Retrying would only delay the actionable error. Pin the no-retry
    contract here so a future widening of the retry tuple (e.g.
    accidentally adding ``APIStatusError`` as the base class) is caught.
    """
    mock_anthropic_client.messages.create.side_effect = anthropic.BadRequestError(
        message="invalid model id",
        response=MagicMock(status_code=400),
        body=None,
    )
    llm = LLMInterface(provider="anthropic")
    with pytest.raises(anthropic.BadRequestError):
        llm._call_anthropic("u", "s")
    assert mock_anthropic_client.messages.create.call_count == 1


def test_call_anthropic_gives_up_after_5_attempts(mock_anthropic_client):
    """The retry policy stops at 5 attempts and reraises the underlying error."""
    mock_anthropic_client.messages.create.side_effect = anthropic.RateLimitError(
        message="rate limit",
        response=MagicMock(status_code=429),
        body=None,
    )
    llm = LLMInterface(provider="anthropic")
    with pytest.raises(anthropic.RateLimitError):
        llm._call_anthropic("u", "s")
    assert mock_anthropic_client.messages.create.call_count == 5


def test_call_anthropic_does_not_retry_on_auth_error(mock_anthropic_client):
    """Auth/permanent errors are NOT in the retry whitelist — they propagate
    immediately, no retries.

    This is the contract the M2 typed-exception refactor locks in: only
    transient errors retry. An `AuthenticationError` indicates a misconfigured
    key and should fail fast, not exhaust 5 attempts and ~30 seconds of jitter.
    """
    mock_anthropic_client.messages.create.side_effect = anthropic.AuthenticationError(
        message="bad key",
        response=MagicMock(status_code=401),
        body=None,
    )
    llm = LLMInterface(provider="anthropic")
    with pytest.raises(anthropic.AuthenticationError):
        llm._call_anthropic("u", "s")
    assert mock_anthropic_client.messages.create.call_count == 1


# ---- retry policy as data: parametrized over (exception, expected_calls) ----
#
# This expresses the typed-allowlist contract declaratively. If a future
# refactor of `_RETRY_LLM` accidentally widens the allowlist (e.g. to
# `(Exception,)`) or drops `stop_after_attempt(5)`, the auth-error case
# (1 expected call) and the rate-limit case (5 expected calls) drift in
# opposite directions and at least one parametrize-case fails. A single
# count==1 test on its own would not catch a wider allowlist combined
# with an unbounded retry — the parametrization makes the discriminator
# explicit.


@pytest.mark.parametrize(
    "make_exc, expected_calls",
    [
        pytest.param(
            lambda: anthropic.RateLimitError(
                message="rate limit",
                response=MagicMock(status_code=429),
                body=None,
            ),
            5,
            id="rate_limit_retries_5x",
        ),
        pytest.param(
            lambda: _AnthropicOverloadedError(
                message="overloaded",
                response=MagicMock(status_code=529),
                body=None,
            ),
            5,
            id="overloaded_retries_5x",
        ),
        pytest.param(
            lambda: anthropic.InternalServerError(
                message="server error",
                response=MagicMock(status_code=500),
                body=None,
            ),
            5,
            id="internal_server_retries_5x",
        ),
        pytest.param(
            lambda: anthropic.APIConnectionError(request=MagicMock()),
            5,
            id="connection_retries_5x",
        ),
        pytest.param(
            lambda: anthropic.AuthenticationError(
                message="bad key",
                response=MagicMock(status_code=401),
                body=None,
            ),
            1,
            id="auth_does_not_retry",
        ),
        pytest.param(
            lambda: anthropic.BadRequestError(
                message="invalid request",
                response=MagicMock(status_code=400),
                body=None,
            ),
            1,
            id="bad_request_does_not_retry",
        ),
    ],
)
def test_anthropic_retry_policy_per_exception_type(
    mock_anthropic_client, make_exc, expected_calls
):
    """The retry policy is a typed allowlist with stop_after_attempt(5).
    Transient errors → 5 calls then reraise. Permanent errors → 1 call then reraise.
    """
    exc = make_exc()
    mock_anthropic_client.messages.create.side_effect = exc
    llm = LLMInterface(provider="anthropic")
    with pytest.raises(type(exc)):
        llm._call_anthropic("u", "s")
    assert mock_anthropic_client.messages.create.call_count == expected_calls


# ---- mock-fidelity edge case: non-text content[0] ----


def test_call_anthropic_raises_attribute_error_on_non_text_first_block(
    mock_anthropic_client,
):
    """Pin the current failure mode: production reads `response.content[0].text`
    unconditionally. If the SDK returns a non-text block first (tool_use,
    refusal block, future block types), an AttributeError surfaces.

    This test exists to lock in the failure surface so a future hardening
    fix (iterate to find a TextBlock, or guard against tool_use blocks)
    has a concrete witness it must update — not to bless the current
    behaviour as desirable. When/if the production code is hardened to
    skip non-text blocks, update this test to assert success returns the
    second block's text instead.

    Why `spec=[]` as the witness rather than a realistic Anthropic
    `tool_use` block shape: the production code's failure mode is
    "AttributeError on `.text`" — that's the same regardless of whether
    block 0 is a real tool_use block, a refusal block, or any future
    block type. `spec=[]` is the minimal witness for "block has no text
    attribute," which is what the failure pivots on. If/when production
    handles non-text blocks intelligently (e.g., skips them rather than
    raising), expand this to assert against a tool_use-shaped mock.
    """
    # Block 0 has no `text` attribute (spec=[] disallows arbitrary attr access);
    # block 1 is a normal text block.
    block_zero = MagicMock(spec=[])  # no `text` attr at all
    block_one = MagicMock(text="actual answer")
    mock_anthropic_client.messages.create.return_value = MagicMock(
        content=[block_zero, block_one]
    )
    llm = LLMInterface(provider="anthropic")
    with pytest.raises(AttributeError):
        llm._call_anthropic("u", "s")


# ---- _call_openai ----


def test_call_openai_happy_path(mock_openai_client):
    """A single successful OpenAI call returns the response content."""
    mock_openai_client.chat.completions.create.return_value = MagicMock(
        choices=[MagicMock(message=MagicMock(content="openai response"))]
    )
    llm = LLMInterface(provider="openai")
    result = llm._call_openai("user", "system")
    assert result == "openai response"
    mock_openai_client.chat.completions.create.assert_called_once()


def test_call_openai_retries_on_rate_limit_then_succeeds(mock_openai_client):
    """OpenAI `RateLimitError` triggers the same retry policy as Anthropic."""
    mock_openai_client.chat.completions.create.side_effect = [
        openai.RateLimitError(
            message="rate limit",
            response=MagicMock(status_code=429),
            body=None,
        ),
        MagicMock(choices=[MagicMock(message=MagicMock(content="ok"))]),
    ]
    llm = LLMInterface(provider="openai")
    assert llm._call_openai("u", "s") == "ok"
    assert mock_openai_client.chat.completions.create.call_count == 2


def test_call_openai_gives_up_after_5_attempts(mock_openai_client):
    """OpenAI 5-attempt-then-raise mirrors the Anthropic policy."""
    mock_openai_client.chat.completions.create.side_effect = openai.RateLimitError(
        message="rate limit",
        response=MagicMock(status_code=429),
        body=None,
    )
    llm = LLMInterface(provider="openai")
    with pytest.raises(openai.RateLimitError):
        llm._call_openai("u", "s")
    assert mock_openai_client.chat.completions.create.call_count == 5


# ---- LLMInterface init / dispatch ----


def test_init_unsupported_provider_raises():
    """An unknown provider name raises ValueError immediately, no retry."""
    with pytest.raises(ValueError, match="Unsupported LLM provider"):
        LLMInterface(provider="huggingface")


def test_supports_native_pdf_only_for_anthropic(
    mock_anthropic_client, mock_openai_client
):
    """Native PDF support is an Anthropic-only capability flag."""
    assert LLMInterface(provider="anthropic").supports_native_pdf() is True
    assert LLMInterface(provider="openai").supports_native_pdf() is False


def test_generate_completion_dispatches_to_provider(
    mock_anthropic_client, mock_openai_client
):
    """`generate_completion` routes to `_call_anthropic` for Anthropic and
    `_call_openai` for OpenAI."""
    mock_anthropic_client.messages.create.return_value = MagicMock(
        content=[MagicMock(text="claude")]
    )
    mock_openai_client.chat.completions.create.return_value = MagicMock(
        choices=[MagicMock(message=MagicMock(content="gpt"))]
    )
    assert LLMInterface(provider="anthropic").generate_completion("p") == "claude"
    assert LLMInterface(provider="openai").generate_completion("p") == "gpt"


# ---- generate_from_pdf branch selection ----


def test_generate_from_pdf_uses_native_for_anthropic(
    mock_anthropic_client, tmp_pdf, monkeypatch
):
    """Anthropic provider takes the `_call_anthropic_with_pdf` branch — no
    PDF text extraction happens."""
    mock_anthropic_client.messages.create.return_value = MagicMock(
        content=[MagicMock(text="native pdf result")]
    )

    # Spy on PDFProcessor to verify it is NOT used on the native branch.
    extract_called = {"count": 0}

    def _spy(*a, **kw):
        extract_called["count"] += 1
        return ([], {})

    monkeypatch.setattr("modules.llm_interface.PDFProcessor.process_pdf", _spy)

    llm = LLMInterface(provider="anthropic")
    result = llm.generate_from_pdf(tmp_pdf, "summarise")
    assert result == "native pdf result"
    assert extract_called["count"] == 0
    mock_anthropic_client.messages.create.assert_called_once()


def test_generate_from_pdf_uses_text_extraction_for_openai(
    mock_openai_client, tmp_pdf, monkeypatch
):
    """OpenAI provider takes the text-extraction fallback branch — PDFProcessor
    is invoked, and the extracted text is appended to the prompt."""
    mock_openai_client.chat.completions.create.return_value = MagicMock(
        choices=[MagicMock(message=MagicMock(content="extracted result"))]
    )

    extract_called = {"count": 0, "captured_chunks": ["extracted body text"]}

    def _spy(self, path):
        extract_called["count"] += 1
        return (extract_called["captured_chunks"], {"page_count": 1})

    monkeypatch.setattr("modules.llm_interface.PDFProcessor.process_pdf", _spy)

    llm = LLMInterface(provider="openai")
    result = llm.generate_from_pdf(tmp_pdf, "summarise")
    assert result == "extracted result"
    assert extract_called["count"] == 1

    # Verify the extracted content reached the API call's user message.
    call_kwargs = mock_openai_client.chat.completions.create.call_args.kwargs
    user_msg = next(m for m in call_kwargs["messages"] if m["role"] == "user")
    assert "extracted body text" in user_msg["content"]


# ---- generate_structured_from_markdown ----


def test_generate_structured_from_markdown_rejects_non_anthropic(mock_openai_client):
    """The markdown+images path requires multimodal support — only Anthropic
    qualifies, so OpenAI must raise."""
    llm = LLMInterface(provider="openai")
    with pytest.raises(ValueError, match="Image support requires Anthropic"):
        llm.generate_structured_from_markdown(
            markdown_content="# title",
            images=[],
            prompt="extract",
            output_format={"cards": "list"},
        )


def test_generate_structured_from_markdown_with_images(mock_anthropic_client, tmp_path):
    """Happy path: markdown content + image list → SDK call carrying the
    encoded images, returning parsed JSON."""
    # Create a tiny image file the encoder will read.
    img = tmp_path / "diagram.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)

    mock_anthropic_client.messages.create.return_value = MagicMock(
        content=[MagicMock(text='{"cards": [{"front": "Q", "back": "A"}]}')]
    )

    llm = LLMInterface(provider="anthropic")
    result = llm.generate_structured_from_markdown(
        markdown_content="# Topic\n\nSome content",
        images=[img],
        prompt="generate cards",
        output_format={"cards": "list"},
    )
    assert result == {"cards": [{"front": "Q", "back": "A"}]}
    mock_anthropic_client.messages.create.assert_called_once()

    # Verify the call carried both text and image content blocks.
    call_kwargs = mock_anthropic_client.messages.create.call_args.kwargs
    content_blocks = call_kwargs["messages"][0]["content"]
    block_types = [b["type"] for b in content_blocks]
    assert "image" in block_types
    assert "text" in block_types


# ---- generate_structured_output JSON-retry loop ----


def test_generate_structured_output_retries_on_bad_json(mock_anthropic_client):
    """The JSON-prompt-retry loop kicks in when the first response fails
    `json.JSONDecodeError`; second attempt succeeds."""
    mock_anthropic_client.messages.create.side_effect = [
        MagicMock(content=[MagicMock(text="not json at all")]),
        MagicMock(content=[MagicMock(text='{"key": "value"}')]),
    ]
    llm = LLMInterface(provider="anthropic")
    result = llm.generate_structured_output(
        prompt="give json", output_format={"key": "string"}
    )
    assert result == {"key": "value"}
    assert mock_anthropic_client.messages.create.call_count == 2


def test_generate_structured_output_gives_up_after_3_json_failures(
    mock_anthropic_client,
):
    """After 3 JSON-decode failures, the wrapper reraises `JSONDecodeError`."""
    mock_anthropic_client.messages.create.return_value = MagicMock(
        content=[MagicMock(text="never valid json")]
    )
    llm = LLMInterface(provider="anthropic")
    with pytest.raises(json.JSONDecodeError):
        llm.generate_structured_output(
            prompt="give json", output_format={"key": "string"}
        )
    assert mock_anthropic_client.messages.create.call_count == 3
