"""
Tests for `modules.llm_interface._extract_json_from_response`.

The helper is pure string processing — no SDK clients are instantiated,
no API keys are required, no network calls are made. Tests run in
milliseconds.

Lock-in goals:

  - The bare-load fast path returns the parsed dict for already-JSON input.
  - The fenced-block path returns the parsed dict for ```json ... ``` input.
  - The fenced-block path correctly handles **multiple** ``` ``` ``json``
    fences in one response — this is the bug that the M2 refactor fixes.
    Old code: `response.split("```json")[1]` silently returned segment 1
    (the content between the first and second `\\`\\`\\`json` markers),
    truncating any subsequent content. New code uses a non-greedy regex
    match that returns the first fenced block correctly.
  - Surrounding prose ("Here's the JSON: { ... }") still parses via the
    outermost-brace fallback.
  - Responses with no JSON raise ``json.JSONDecodeError`` rather than
    silently returning a wrong result.
"""

import json

import pytest

from modules.llm_interface import _extract_json_from_response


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
