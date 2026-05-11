"""Tests for `backend/api/v1/rag.py` streaming endpoint (R3).

Covers the four locked scenarios from REVIEW-R3-streaming.md §3:

  1. Happy path: mocked Anthropic stream emits 3 token chunks, then a
     final JSON blob with valid citations. The test reads the SSE
     stream via `TestClient.stream()` + `iter_lines()` and asserts the
     event sequence: retrieved → 3× token → citations.

  2. Empty retrieval: the query matches no chunks. The endpoint still
     emits a `retrieved` event (empty array) and a terminal `citations`
     event (empty array). The stream does NOT emit token events when
     the LLM call returns immediately (the mock stream yields nothing).

  3. Mid-stream OverloadedError: the mock yields N tokens, then raises
     `anthropic.OverloadedError`. The endpoint emits at least one token
     event, then a terminal `error` event, then the connection closes.

  4. Citation hallucination during streaming: the LLM yields the full
     JSON answer with a `chunk_id` that wasn't in the retrieved set.
     Headers are already flushed (we've sent `retrieved` + tokens), so
     the endpoint surfaces this as a terminal `error` event rather
     than an HTTP 502. Frontend behaves identically to other mid-stream
     errors (Regenerate available).

Tests patch the LLM at the service-layer call site (the same pattern
as `tests/api/test_rag.py`); they don't reach the SDK level. The
streaming-stream tests use `TestClient.stream(...)` which fans out
to httpx; per SURVEY-rag-streaming §Integration touchpoint 3 we use
`iter_lines()` rather than `iter_content(chunk_size=None)` (the latter
infinite-loops on `TestClient` per fastapi#2386).
"""

from __future__ import annotations

import json
import struct
from collections.abc import AsyncIterator
from unittest.mock import MagicMock

import anthropic
import httpx
import pytest
from sqlalchemy import text

from backend.db.models import Chunk, Paper


# ---------- helpers (mirror test_rag.py for symmetry) ----------


def _serialize_vec(vec: list[float]) -> bytes:
    return struct.pack(f"{len(vec)}f", *vec)


def _seed_paper(
    db_session, title: str, chunk_texts: list[str], vec: list[float]
) -> tuple[Paper, list[int]]:
    paper = Paper(
        user_id=1,
        title=title,
        source="upload",
        file_path=f"/tmp/{title}.pdf",
    )
    db_session.add(paper)
    db_session.commit()
    db_session.refresh(paper)

    chunk_ids: list[int] = []
    for i, t in enumerate(chunk_texts):
        c = Chunk(
            user_id=1,
            paper_id=paper.id,
            chunk_index=i,
            text=t,
            page_start=i + 1,
            page_end=i + 1,
            token_count=len(t.split()),
            embedding_model_version="text-embedding-3-small",
            embedding_status="ready",
        )
        db_session.add(c)
        db_session.commit()
        db_session.refresh(c)
        chunk_ids.append(c.id)
        db_session.execute(
            text(
                "INSERT INTO chunk_embeddings(chunk_id, embedding) "
                "VALUES (:cid, :e)"
            ),
            {"cid": c.id, "e": _serialize_vec(vec)},
        )
    db_session.commit()
    return paper, chunk_ids


def _patch_embed(monkeypatch, vec: list[float]) -> MagicMock:
    fake = MagicMock()
    fake.embed.return_value = [vec]
    monkeypatch.setattr(
        "backend.services.rag_service.EmbeddingInterface",
        lambda **_kwargs: fake,
    )
    return fake


def _patch_llm_stream(
    monkeypatch,
    chunks: list[str],
    mid_stream_exc: Exception | None = None,
) -> MagicMock:
    """Patch `LLMInterface.stream_generate_completion` to yield `chunks`,
    optionally raising `mid_stream_exc` after they're all yielded.

    Each invocation of the patched `LLMInterface()` constructor returns
    a fresh MagicMock whose `stream_generate_completion(...)` is an
    async generator. The mock yields the canned chunks one-by-one;
    if `mid_stream_exc` is set, it raises after the last chunk so
    tests can simulate "tokens flowed, then upstream died."
    """
    fake = MagicMock()

    async def _stream(
        prompt: str,
        system_prompt: str = "You are a helpful assistant.",
        **kwargs,
    ) -> AsyncIterator[str]:
        for c in chunks:
            yield c
        if mid_stream_exc is not None:
            raise mid_stream_exc

    fake.stream_generate_completion = _stream
    monkeypatch.setattr(
        "backend.services.rag_service.LLMInterface",
        lambda **_kwargs: fake,
    )
    return fake


def _parse_sse_events(raw_lines: list[str]) -> list[dict]:
    """Parse the raw SSE lines (post-`iter_lines`) into event dicts.

    SSE framing: each event is `event: <name>\\n` then `data: <json>\\n`
    then a blank-line terminator. sse-starlette also emits keep-alive
    `: ping` comments which we skip.

    Returns a list of `{event, data}` dicts where `data` is the parsed
    JSON payload.
    """
    events: list[dict] = []
    cur: dict = {}
    for line in raw_lines:
        if not line:
            if cur:
                events.append(cur)
                cur = {}
            continue
        if line.startswith(":"):
            # SSE comment / keep-alive ping
            continue
        if line.startswith("event:"):
            cur["event"] = line[len("event:") :].strip()
        elif line.startswith("data:"):
            payload = line[len("data:") :].strip()
            try:
                cur["data"] = json.loads(payload)
            except json.JSONDecodeError:
                cur["data"] = payload
    if cur:
        events.append(cur)
    return events


# ---------- (1) happy path ----------


def test_stream_happy_path_emits_retrieved_tokens_citations(
    client, db_session, monkeypatch
):
    v = [0.5 / (1536**0.5)] * 1536
    paper, [cid] = _seed_paper(
        db_session, "P1", ["multi-head attention chunk text"], v
    )
    _patch_embed(monkeypatch, v)

    # The streaming LLM emits 3 token chunks that together spell out a
    # valid {answer, citations} JSON blob the service can parse at the
    # end of the stream.
    full_response = json.dumps(
        {
            "answer": "Attention attends jointly.",
            "citations": [
                {
                    "chunk_id": cid,
                    "paper_id": paper.id,
                    "page": 1,
                    "quote": "multi-head attention",
                }
            ],
        }
    )
    # Split into three chunks of roughly equal length so the test sees
    # 3+ token events (test asserts the event TYPES, not exact split).
    third = len(full_response) // 3
    chunks = [
        full_response[:third],
        full_response[third : 2 * third],
        full_response[2 * third :],
    ]
    _patch_llm_stream(monkeypatch, chunks)

    with client.stream(
        "POST",
        "/api/v1/rag/query/stream",
        json={"query": "What is attention?", "paper_id": paper.id},
    ) as r:
        assert r.status_code == 200, r.read().decode()
        assert r.headers["content-type"].startswith("text/event-stream")
        lines = list(r.iter_lines())

    events = _parse_sse_events(lines)
    types = [e["event"] for e in events]

    # CRITIQUE-r3.md #13 — structural ordering assertion. Sequence is
    # exactly one `retrieved`, followed by one-or-more `token`, then
    # exactly one `citations`. A regression that interleaved (e.g. a
    # token appearing before `retrieved`, or after `citations`) would
    # not be caught by the prior `count >= 3` assertion.
    assert types[0] == "retrieved"
    assert types[-1] == "citations"
    # Every intermediate event must be a token. No other event types
    # allowed in the middle of the sequence.
    assert all(t == "token" for t in types[1:-1]), (
        f"Expected only 'token' between retrieved and citations; got {types}"
    )
    assert types.count("token") >= 3
    # Sanity: only one retrieved and only one citations event.
    assert types.count("retrieved") == 1
    assert types.count("citations") == 1

    # The retrieved event carries the seeded chunk's metadata.
    retrieved_event = events[0]
    assert isinstance(retrieved_event["data"], list)
    assert len(retrieved_event["data"]) == 1
    assert retrieved_event["data"][0]["chunk_id"] == cid
    assert retrieved_event["data"][0]["paper_id"] == paper.id

    # The terminal citations event has the validated citation.
    citations_event = events[-1]
    assert isinstance(citations_event["data"], list)
    assert len(citations_event["data"]) == 1
    assert citations_event["data"][0]["chunk_id"] == cid
    assert citations_event["data"][0]["paper_id"] == paper.id

    # Reconstruct the answer text from the token events; should match
    # the original JSON blob (or at least parse to the same answer).
    reassembled = "".join(
        e["data"] for e in events if e["event"] == "token"
    )
    parsed = json.loads(reassembled)
    assert parsed["answer"] == "Attention attends jointly."


# ---------- (2) empty retrieval ----------


def test_stream_empty_retrieval_emits_empty_retrieved_and_citations(
    client, db_session, monkeypatch
):
    # No paper seeded → no chunks in the DB → retrieval returns empty.
    _patch_embed(monkeypatch, [0.5 / (1536**0.5)] * 1536)

    # The LLM is still called (the prompt explains "no passages found")
    # but the response is a JSON blob with an empty citations array -
    # the prompt instructs the model to refuse when no passages match.
    empty_response = json.dumps(
        {
            "answer": "The passages don't contain an answer.",
            "citations": [],
        }
    )
    _patch_llm_stream(monkeypatch, [empty_response])

    with client.stream(
        "POST",
        "/api/v1/rag/query/stream",
        json={"query": "unmatchable nonsense xyzpqr"},
    ) as r:
        assert r.status_code == 200
        lines = list(r.iter_lines())

    events = _parse_sse_events(lines)
    types = [e["event"] for e in events]

    assert types[0] == "retrieved"
    # Retrieved event payload is an empty array.
    assert events[0]["data"] == []

    # The terminal event is `citations` with empty array.
    assert types[-1] == "citations"
    assert events[-1]["data"] == []

    # CRITIQUE-r3.md #13 — between retrieved and citations only token
    # events are valid (zero or more — this test allows zero).
    assert all(t == "token" for t in types[1:-1]), (
        f"Unexpected event type between retrieved and citations: {types}"
    )
    assert types.count("retrieved") == 1
    assert types.count("citations") == 1


# ---------- (3) mid-stream OverloadedError ----------


def test_stream_mid_stream_overloaded_error_emits_error_event(
    client, db_session, monkeypatch
):
    v = [0.5 / (1536**0.5)] * 1536
    paper, [cid] = _seed_paper(db_session, "P2", ["bert chunk"], v)
    _patch_embed(monkeypatch, v)

    # Build a mock OverloadedError exception with the body structure
    # the SDK emits (per SURVEY-rag-streaming §Axis B - body.error.type
    # carries the real error classification).
    overloaded = anthropic.APIStatusError(
        message="overloaded",
        response=httpx.Response(
            status_code=200,
            request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"),
        ),
        body={"error": {"type": "overloaded_error", "message": "we are overloaded"}},
    )

    # Yield 2 token chunks, then raise mid-stream. We don't bother
    # making the chunks valid JSON because the stream dies before
    # the parse step.
    _patch_llm_stream(
        monkeypatch,
        ['{"answer": "Attention is', ' all you need...'],
        mid_stream_exc=overloaded,
    )

    with client.stream(
        "POST",
        "/api/v1/rag/query/stream",
        json={"query": "What is attention?", "paper_id": paper.id},
    ) as r:
        assert r.status_code == 200
        lines = list(r.iter_lines())

    events = _parse_sse_events(lines)
    types = [e["event"] for e in events]

    # CRITIQUE-r3.md #13 — structural mid-stream-error sequence:
    # retrieved → token+ → error (terminal). No citations.
    assert types[0] == "retrieved"
    assert types[-1] == "error"
    assert types.count("token") >= 1
    # Every event between the first (retrieved) and last (error) is a token.
    assert all(t == "token" for t in types[1:-1]), (
        f"Unexpected event between retrieved and error: {types}"
    )
    # Exactly one retrieved and one error.
    assert types.count("retrieved") == 1
    assert types.count("error") == 1

    # The error event surfaces the classified type (`overloaded_error`)
    # from the body, not the (incorrect) status code.
    error_payload = events[-1]["data"]
    assert "overloaded_error" in error_payload

    # No `citations` event - the stream terminated on error.
    assert "citations" not in types


# ---------- (4) citation hallucination during streaming ----------


def test_stream_citation_hallucination_emits_error_event(
    client, db_session, monkeypatch
):
    v = [0.5 / (1536**0.5)] * 1536
    paper, [cid] = _seed_paper(db_session, "P3", ["legit chunk"], v)
    _patch_embed(monkeypatch, v)

    # The LLM emits a valid JSON answer, but with a chunk_id that
    # WASN'T in the retrieved set (cid + 999). Headers were already
    # flushed for the retrieved + token events, so this can't return
    # an HTTP 502 - it must surface as a terminal error event.
    hallucinated = json.dumps(
        {
            "answer": "Some confidently fabricated claim.",
            "citations": [
                {
                    "chunk_id": cid + 999,  # not in retrieved set
                    "paper_id": paper.id,
                    "page": 1,
                    "quote": "imagined passage",
                }
            ],
        }
    )
    _patch_llm_stream(monkeypatch, [hallucinated])

    with client.stream(
        "POST",
        "/api/v1/rag/query/stream",
        json={"query": "anything", "paper_id": paper.id},
    ) as r:
        # The HTTP status is 200 because the stream opened normally;
        # the hallucination is surfaced over the event channel.
        assert r.status_code == 200
        lines = list(r.iter_lines())

    events = _parse_sse_events(lines)
    types = [e["event"] for e in events]

    # CRITIQUE-r3.md #13 — same structural sequence as the mid-stream
    # error test, but the error is emitted by the post-stream citation
    # validator rather than an SDK exception. Sequence is still:
    # retrieved → token+ → error.
    assert types[0] == "retrieved"
    assert types[-1] == "error"
    assert types.count("token") >= 1
    assert all(t == "token" for t in types[1:-1]), (
        f"Unexpected event between retrieved and error: {types}"
    )
    assert types.count("retrieved") == 1
    assert types.count("error") == 1

    # Error message names the failure mode clearly so a UI banner can
    # tell the user why Regenerate is the recovery path.
    error_payload = events[-1]["data"]
    assert "citation_hallucination" in error_payload
    assert "citations" not in types


# ---------- (5) validation gates fire BEFORE the stream opens ----------


def test_stream_rejects_empty_query_with_422(client):
    """Empty query → 422 before EventSourceResponse is constructed.

    The frontend can branch on HTTP-level errors (422) vs. event-level
    errors (terminal `error` event). Empty/whitespace query is the
    former.
    """
    resp = client.post(
        "/api/v1/rag/query/stream",
        json={"query": "   "},
    )
    assert resp.status_code == 422
    assert "non-empty" in resp.json()["detail"]


def test_stream_rejects_out_of_range_top_k_with_422(client):
    """top_k outside [1, 20] → 422 before the stream opens.

    Same justification as `_MAX_TOP_K` on the non-streaming route:
    runaway clients can't blow the latency budget by demanding 1000
    chunks per query.
    """
    resp = client.post(
        "/api/v1/rag/query/stream",
        json={"query": "hello", "top_k": 999},
    )
    assert resp.status_code == 422
    assert "top_k" in resp.json()["detail"]


# ---------- (6) pre-stream typed-exception classification ----------
#
# CRITIQUE-r3.md #1 regression: an unguarded `except APIStatusError`
# would swallow `RateLimitError` (429) and `InternalServerError` (500)
# subclasses and feed them through `_classify_anthropic_error`, which
# only knows about the SDK-bug-#1258 mid-stream-via-200 envelope.
# A real 429 has no `body.error.type`, so it would degrade to the
# generic `"api_error"` string — losing the actionable class name.
#
# The fix gates the body-reader on `status_code == 200`. For real HTTP
# error codes we emit `upstream_error: RateLimitError` etc.


def test_stream_pre_stream_rate_limit_error_surfaces_typed_name(
    client, db_session, monkeypatch
):
    """An Anthropic 429 pre-stream surfaces as `upstream_error: RateLimitError`.

    Before the fix this would have routed through the body-reader and
    emitted `upstream_error: api_error` (since the 429 envelope has no
    `body.error.type` in the SDK-bug-#1258 sense — it's a real HTTP
    error, not the tunneled mid-stream variant).
    """
    v = [0.5 / (1536**0.5)] * 1536
    paper, [_cid] = _seed_paper(db_session, "P-RL", ["chunk"], v)
    _patch_embed(monkeypatch, v)

    # `RateLimitError` is a subclass of `APIStatusError`. Construct one
    # with the real 429 status code, NOT the 200 SDK-bug shape.
    rate_limit = anthropic.RateLimitError(
        message="rate limited",
        response=httpx.Response(
            status_code=429,
            request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"),
        ),
        body={"error": {"type": "rate_limit_error", "message": "slow down"}},
    )

    # No tokens yielded before the exception — this is the pre-stream
    # exhaust case (retry already consumed its budget upstream).
    _patch_llm_stream(monkeypatch, [], mid_stream_exc=rate_limit)

    with client.stream(
        "POST",
        "/api/v1/rag/query/stream",
        json={"query": "anything", "paper_id": paper.id},
    ) as r:
        assert r.status_code == 200
        lines = list(r.iter_lines())

    events = _parse_sse_events(lines)
    types = [e["event"] for e in events]

    # Sequence: retrieved → error. No tokens (the LLM exception fired
    # before any chunks were yielded).
    assert types[0] == "retrieved"
    assert types[-1] == "error"
    assert "token" not in types
    assert "citations" not in types

    # The error event carries the typed class name, NOT the generic
    # body-reader fallback `"api_error"`.
    error_payload = events[-1]["data"]
    assert "RateLimitError" in error_payload, (
        f"Expected typed class name; got: {error_payload}"
    )


def test_stream_pre_stream_internal_server_error_surfaces_typed_name(
    client, db_session, monkeypatch
):
    """An Anthropic 500 pre-stream surfaces as `upstream_error: InternalServerError`."""
    v = [0.5 / (1536**0.5)] * 1536
    paper, [_cid] = _seed_paper(db_session, "P-500", ["chunk"], v)
    _patch_embed(monkeypatch, v)

    server_err = anthropic.InternalServerError(
        message="server boom",
        response=httpx.Response(
            status_code=500,
            request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"),
        ),
        body={"error": {"type": "api_error", "message": "internal"}},
    )

    _patch_llm_stream(monkeypatch, [], mid_stream_exc=server_err)

    with client.stream(
        "POST",
        "/api/v1/rag/query/stream",
        json={"query": "anything", "paper_id": paper.id},
    ) as r:
        assert r.status_code == 200
        lines = list(r.iter_lines())

    events = _parse_sse_events(lines)
    error_payload = events[-1]["data"]
    assert "InternalServerError" in error_payload, (
        f"Expected typed class name; got: {error_payload}"
    )
