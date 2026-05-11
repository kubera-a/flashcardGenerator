"""RAG retrieve + generate orchestration (R2).

Three public entry points:

  - ``retrieve(query, paper_id, top_k, user_id)`` -> List[ChunkWithScore]
      Embeds the query and runs flat-KNN over `chunk_embeddings`,
      joined back to `chunks` for text + page refs. Filters by
      `user_id` and (optional) `paper_id` post-MATCH (sqlite-vec's
      vec0 module only supports `WHERE embedding MATCH ? AND k = ?`;
      compound predicates have to land in the JOIN).

  - ``generate_answer(query, retrieved, paper_id)`` -> RAGAnswer
      Builds the citation-first prompt, calls
      ``LLMInterface.generate_structured_output``, validates every
      `citation.chunk_id` against the retrieved set, and returns the
      validated RAGAnswer. On validation failure, raises
      ``CitationHallucinationError`` — the route layer maps to 502.

  - ``query(query, paper_id, top_k, user_id)`` -> RAGAnswer
      Convenience orchestrator. Default `top_k=3` when `paper_id` is
      set (Explain), `top_k=8` otherwise (Ask Library — non-streaming
      surface used in R2 for symmetry; R3 streams it).

Architectural contract:
  - Service layer does not own HTTP semantics. The route raises
    `HTTPException` based on the typed exceptions this module emits.
  - Citation validation is a separate function so it can be unit-
    tested without spinning up the full pipeline.
  - The single LLMInterface client construction is lazy / per-call so
    test patching at the call site works the same way it does for
    `paper_service.EmbeddingInterface`.
"""

from __future__ import annotations

import json
import logging
import struct
from collections.abc import AsyncIterator
from typing import Any

import anthropic
import openai
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session

from backend.db.models import Chunk
from backend.db.schemas import Citation, RAGAnswer, RAGChunkWithScore
from backend.services.rag_prompts import build_rag_prompt
from modules.embedding_interface import EmbeddingInterface
from modules.llm_interface import LLMInterface, _extract_json_from_response

logger = logging.getLogger(__name__)


# Default `top_k` per the locked RAG-DECISIONS.md §1 latency table:
#   - Explain (single paper) ranks 3 chunks
#   - Ask Library (cross-library) ranks 8 chunks
# Cap is enforced at the route layer; the service trusts the value it
# receives.
DEFAULT_TOP_K_SINGLE_PAPER = 3
DEFAULT_TOP_K_CROSS_LIBRARY = 8

# Over-fetch multiplier for the paper_id-filter case (CRITIQUE-r2.md #8).
# The vec0 module returns the nearest `knn_k` chunks across the WHOLE
# corpus regardless of any post-JOIN predicate, so when a `paper_id`
# filter is set we pull more than `top_k` from vec0 to be confident at
# least `top_k` belong to the requested paper. 20x is a defensive
# over-fetch that handles the case where the requested paper's nearest
# chunks rank 20× deeper than the global top in distance space. Capped
# at `PAPER_ID_OVERFETCH_MAX` so the pre-filter scan stays bounded even
# at the max allowed `top_k`. Calibrate via the golden-corpus
# `test_paper_id_overfetch_pulls_enough_chunks` test if the multiplier
# changes.
PAPER_ID_OVERFETCH_MULTIPLIER = 20
# Cap calibrated so the multiplier holds at the upper bound of valid
# `top_k`. The route layer caps `top_k` at 20 (`_MAX_TOP_K` in
# backend/api/v1/rag.py), so `20 * PAPER_ID_OVERFETCH_MULTIPLIER = 400`
# is the largest knn_k the service will ever request from vec0. Setting
# PAPER_ID_OVERFETCH_MAX below 400 would silently degrade the effective
# multiplier at top_k=20 — see CRITIQUE-r2-cycle2.md #5. Flat-KNN over
# a v1-scale (≤ 50K-chunk) corpus at k=400 is still single-digit
# milliseconds, so the raised cap has no perf cost.
PAPER_ID_OVERFETCH_MAX = 400


class CitationHallucinationError(Exception):
    """Raised when the LLM emits a `chunk_id` not in the retrieved set.

    Server fail-fasts on miss per RAG-DECISIONS.md §2.3 — semantic
    similarity check (is the cited chunk *actually relevant* to the
    claim) is v1.5+. The route handler catches this and returns 502.

    Attributes:
        bad_chunk_ids: The `chunk_id`s the LLM emitted that weren't
            in the retrieved set.
        retrieved_ids: The set of legal `chunk_id`s the LLM was given.
    """

    def __init__(self, bad_chunk_ids: list[int], retrieved_ids: set[int]):
        self.bad_chunk_ids = bad_chunk_ids
        self.retrieved_ids = retrieved_ids
        super().__init__(
            f"LLM emitted citations with chunk_ids not in retrieved set: "
            f"{bad_chunk_ids}; legal ids were {sorted(retrieved_ids)}"
        )


def _serialize_query_vector(vec: list[float]) -> bytes:
    """Pack a 1-D float embedding as raw little-endian float32 bytes.

    Mirrors `paper_service._serialize_vector`. Kept local so the two
    services don't import each other's helpers — sqlite-vec's wire
    format is a stable shared contract, not an internal detail.
    """
    return struct.pack(f"{len(vec)}f", *vec)


def retrieve(
    db: Session,
    query: str,
    paper_id: int | None = None,
    top_k: int = DEFAULT_TOP_K_SINGLE_PAPER,
    user_id: int = 1,
) -> list[RAGChunkWithScore]:
    """Embed the query and run flat-KNN over `chunk_embeddings`.

    The vec0 module only supports `WHERE embedding MATCH ? AND k = ?`
    — see CRITIQUE-r0.md #12 + database.py docstring. Compound filter
    predicates (`user_id`, `paper_id`, `embedding_status`) are applied
    *after* the MATCH via a JOIN to the `chunks` table. We over-fetch
    from vec0 by a safety factor when a `paper_id` filter is set, so
    post-join filtering doesn't starve the top-k:

      - No paper_id filter: fetch k from vec0, JOIN, return.
      - With paper_id filter: fetch
        ``min(k * PAPER_ID_OVERFETCH_MULTIPLIER, PAPER_ID_OVERFETCH_MAX)``
        from vec0, then filter on the join.

    The JOIN also enforces `embedding_status='ready'` (CRITIQUE-r2.md
    #1). The vec0 table can contain rows whose `chunks.embedding_status`
    is `pending` or `failed` (e.g., a mid-flight transaction or
    backfill); the JOIN-side predicate makes "retrieve never returns a
    non-ready chunk" a true invariant rather than an implicit one.

    This is acceptable at v1 corpus scale (≤ 50K chunks). At larger
    scales the over-fetch becomes O(N); the production-delta is to
    move filter predicates into the chunks JOIN as a pre-filter, or
    swap to an HNSW index that supports filtered KNN natively (R4
    deferred work).

    Args:
        db: Active SQLAlchemy session bound to the engine with
            `sqlite-vec` extension loaded.
        query: Natural-language query.
        paper_id: Optional — if set, restricts results to that paper.
        top_k: Number of chunks to return. Capped to [1, 20] at the
            route layer.
        user_id: Multi-user owner filter; default 1 in v1.

    Returns:
        Top-k retrieved chunks, ranked by ascending distance (closer
        first). Chunks with `embedding_status` other than `'ready'`
        are excluded.
    """
    if not query.strip():
        return []

    # Embed the query — one row in the batch.
    embed_client = EmbeddingInterface(provider="openai")
    [query_vec] = embed_client.embed([query])
    query_bytes = _serialize_query_vector(query_vec)

    # Over-fetch when a paper_id filter is set so the post-JOIN
    # filtering doesn't starve the top-k. The multiplier is module-
    # level (PAPER_ID_OVERFETCH_MULTIPLIER) and calibrated against
    # the golden-corpus over-fetch guardrail test.
    knn_k = (
        top_k * PAPER_ID_OVERFETCH_MULTIPLIER if paper_id is not None else top_k
    )
    knn_k = min(knn_k, PAPER_ID_OVERFETCH_MAX)

    # vec0 + JOIN: pull the nearest knn_k chunk_ids from
    # `chunk_embeddings`, JOIN to `chunks` for text + paper_id + pages,
    # filter to the requesting user, ready-embeddings only, and
    # (optional) paper_id, ORDER BY distance, LIMIT to the requested
    # top_k.
    rows = db.execute(
        sql_text(
            """
            SELECT
                ce.chunk_id,
                ce.distance,
                c.paper_id,
                c.chunk_index,
                c.text,
                c.page_start,
                c.page_end
            FROM chunk_embeddings ce
            JOIN chunks c ON c.id = ce.chunk_id
            WHERE ce.embedding MATCH :qvec AND ce.k = :knn_k
              AND c.user_id = :user_id
              AND c.embedding_status = 'ready'
              AND (:paper_id IS NULL OR c.paper_id = :paper_id)
            ORDER BY ce.distance
            LIMIT :top_k
            """
        ),
        {
            "qvec": query_bytes,
            "knn_k": knn_k,
            "user_id": user_id,
            "paper_id": paper_id,
            "top_k": top_k,
        },
    ).all()

    return [
        RAGChunkWithScore(
            chunk_id=row.chunk_id,
            paper_id=row.paper_id,
            chunk_index=row.chunk_index,
            text=row.text,
            page_start=row.page_start,
            page_end=row.page_end,
            score=float(row.distance),
        )
        for row in rows
    ]


def validate_citations(
    response: dict, retrieved_ids: set[int]
) -> list[int]:
    """Return the list of `chunk_id`s in `response` that weren't retrieved.

    Pure function — no exceptions, no DB. Empty return list means the
    response is well-grounded. Non-empty means at least one citation
    was hallucinated.

    The caller decides what to do with the result (raise, log,
    repair). For v1, `query(...)` raises ``CitationHallucinationError``
    on non-empty.

    See the Foundation gate item in ROADMAP-RAG.md and
    SURVEY-rag-citations.md §Axis B for why fail-fast is correct here
    (vs. partial filtering).
    """
    if not isinstance(response, dict):
        return []
    citations = response.get("citations") or []
    bad: list[int] = []
    for citation in citations:
        if not isinstance(citation, dict):
            continue
        cid = citation.get("chunk_id")
        if not isinstance(cid, int):
            # Non-int chunk_id is also a hallucination — coerce
            # detection so the route layer surfaces a 502 rather than
            # a 200 with bogus citations.
            bad.append(cid if cid is not None else -1)
            continue
        if cid not in retrieved_ids:
            bad.append(cid)
    return bad


def generate_answer(
    query: str,
    retrieved: list[RAGChunkWithScore],
    paper_id: int | None,
) -> RAGAnswer:
    """Build the prompt, call the LLM, validate the response.

    Raises ``CitationHallucinationError`` if the LLM emits a
    `chunk_id` not in the retrieved set. Caller maps to HTTP 502.

    Args:
        query: User question.
        retrieved: The chunks shown to the LLM. Must match what's in
            the prompt — citation validation intersects against
            `{c.chunk_id for c in retrieved}`.
        paper_id: Single-paper scope marker (informational, passed
            through to `build_rag_prompt` for future A3 routing).

    Returns:
        A validated `RAGAnswer`.
    """
    user_prompt, system_prompt, output_format = build_rag_prompt(
        query, retrieved, paper_id
    )

    llm = LLMInterface()
    response = llm.generate_structured_output(
        prompt=user_prompt,
        output_format=output_format,
        system_prompt=system_prompt,
    )

    retrieved_ids = {c.chunk_id for c in retrieved}
    bad = validate_citations(response, retrieved_ids)
    if bad:
        # Log so a future audit can pinpoint which prompt / model the
        # hallucination happened on. Don't leak the prompt body — it
        # may contain user content.
        logger.warning(
            "RAG citation hallucination: bad=%s retrieved=%s",
            bad,
            sorted(retrieved_ids),
        )
        raise CitationHallucinationError(bad, retrieved_ids)

    # Build the typed response. Tolerate optional `paper_id` on a
    # citation (model may omit it if it's redundant with the chunk_id
    # join) by re-looking it up from the retrieved set.
    retrieved_by_chunk = {c.chunk_id: c for c in retrieved}
    citations: list[Citation] = []
    for c in response.get("citations") or []:
        cid = c["chunk_id"]
        # We already passed validate_citations; cid is definitely an int
        # and definitely in retrieved_by_chunk.
        retrieved_chunk = retrieved_by_chunk[cid]
        pid = c.get("paper_id")
        if not isinstance(pid, int):
            pid = retrieved_chunk.paper_id
        page = c.get("page")
        if not isinstance(page, int):
            page = retrieved_chunk.page_start
        citations.append(
            Citation(
                chunk_id=cid,
                paper_id=pid,
                page=page,
                quote=str(c.get("quote", "")),
            )
        )

    return RAGAnswer(
        answer=str(response.get("answer", "")),
        citations=citations,
    )


def query(
    db: Session,
    query_text: str,
    paper_id: int | None = None,
    top_k: int | None = None,
    user_id: int = 1,
) -> RAGAnswer:
    """End-to-end orchestrator: retrieve + generate + validate.

    Default `top_k` depends on the scope: 3 chunks for single-paper
    Explain (per RAG-DECISIONS.md §1), 8 for cross-library Ask Library.

    Args:
        db: SQLAlchemy session.
        query_text: User question.
        paper_id: Optional single-paper scope. `None` = cross-library.
        top_k: Override the default. Service trusts the value;
            route layer caps to [1, 20].
        user_id: Multi-user owner; default 1 in v1.

    Returns:
        A validated `RAGAnswer`.

    Raises:
        CitationHallucinationError: LLM emitted a `chunk_id` not in
            the retrieved set. Route maps to HTTP 502.
    """
    resolved_top_k = top_k if top_k is not None else (
        DEFAULT_TOP_K_SINGLE_PAPER
        if paper_id is not None
        else DEFAULT_TOP_K_CROSS_LIBRARY
    )

    retrieved = retrieve(
        db,
        query=query_text,
        paper_id=paper_id,
        top_k=resolved_top_k,
        user_id=user_id,
    )
    return generate_answer(query_text, retrieved, paper_id)


# ---------- R3 streaming surface ----------
#
# `query_stream` yields a sequence of typed events:
#
#   {"type": "retrieved", "data": [<chunk metadata>, ...]}  - exactly one, first
#   {"type": "token",     "data": "<text chunk>"}           - zero or more
#   {"type": "citations", "data": [<Citation dict>, ...]}   - exactly one terminal
#   {"type": "error",     "data": "<message>"}              - exactly one terminal on failure
#
# The endpoint layer translates these dicts to SSE `event:` lines via
# `EventSourceResponse`. Service-layer event dicts stay free of SSE-wire
# concerns (no `data: ` prefix, no `\n\n` terminator) so the function
# remains testable as a plain async generator.
#
# RETRY CONTRACT (load-bearing — see SURVEY-rag-streaming §Axis B and
# learning-docs/08-streaming-with-retry-composition.md):
#
#   - Pre-stream errors (the request hasn't yielded its first byte yet)
#     are retried by `_RETRY_LLM` on `_open_anthropic_stream` /
#     `_open_openai_stream` inside `LLMInterface.stream_generate_completion`.
#     If retries exhaust pre-stream, the exception surfaces here and we
#     yield `{"type": "error", ...}` before the very first event - the
#     caller still sees the typed error event, just with no tokens.
#
#   - Mid-stream errors (after at least one token has been yielded to
#     the SSE consumer) are NOT retried. Wrapping retry around an
#     already-flushed stream would double-stream to the client or
#     require buffering the whole answer - either way it defeats
#     streaming. We catch the exception, yield an `error` event, and
#     return.
#
#   - Anthropic mid-stream errors: the SDK raises `APIStatusError`
#     with `status_code=200` (known SDK bug #1258) and the real error
#     type embedded in `exc.body['error']['type']`. We classify via
#     the body, not the status code.
#
#   - Citation hallucination during streaming is NOT a 502 (those
#     headers have already been flushed). It surfaces as a terminal
#     `error` event so the frontend can render the partial answer +
#     a Regenerate affordance.


def _classify_anthropic_error(exc: Exception) -> str:
    """Return a human-readable type tag for an Anthropic mid-stream error.

    Per SURVEY-rag-streaming §Axis B and Anthropic SDK issue #1258,
    mid-stream errors return HTTP 200 with the real error type in
    `exc.body['error']['type']`. The status code is wrong; the body
    type is right. Read the body.

    CRITIQUE-r3-cycle2.md #4 — defensively gate on `status_code == 200`
    at the function boundary. The current sole caller (`query_stream`)
    already pre-gates, but a future caller (logging utility, different
    endpoint) that forgets to pre-gate would otherwise re-introduce
    the Cycle-1 bug of misclassifying real 429s/500s as `"api_error"`.
    For non-200 status codes, fall through to the typed class name.

    Defensive: returns `"api_error"` when the body has no usable type,
    so the caller never crashes on a malformed exception envelope.
    """
    # If this isn't a 200-tunneled mid-stream error, the body is
    # irrelevant — the typed exception class is the real signal.
    status_code = getattr(exc, "status_code", None)
    if status_code is not None and status_code != 200:
        return type(exc).__name__
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            t = err.get("type")
            if isinstance(t, str):
                return t
    return "api_error"


async def query_stream(
    db: Session,
    query_text: str,
    paper_id: int | None = None,
    top_k: int | None = None,
    user_id: int = 1,
) -> AsyncIterator[dict[str, Any]]:
    """End-to-end streaming orchestrator.

    Yields typed event dicts the SSE route translates to wire frames.
    See the long module-level comment above for the event contract and
    the retry contract.

    Mirrors `query(...)` for retrieval + default top_k resolution. The
    LLM call switches from `generate_structured_output` (blocking) to
    `stream_generate_completion` (token-by-token). Citation validation
    happens after the stream completes by parsing the accumulated JSON
    text — same fail-fast rule, just at the end instead of upfront.

    Args:
        db: SQLAlchemy session.
        query_text: User question.
        paper_id: Optional single-paper scope. `None` = cross-library.
        top_k: Override the default; service trusts the value.
        user_id: Multi-user owner; default 1 in v1.

    Yields:
        Event dicts of shape `{type, data}`. See module-level comment.
    """
    resolved_top_k = top_k if top_k is not None else (
        DEFAULT_TOP_K_SINGLE_PAPER
        if paper_id is not None
        else DEFAULT_TOP_K_CROSS_LIBRARY
    )

    # Retrieval is synchronous - the only async surface is the LLM
    # stream. Surfacing retrieved chunks first lets the frontend paint
    # citation skeletons in the ~50-200 ms before the first token.
    try:
        retrieved = retrieve(
            db,
            query=query_text,
            paper_id=paper_id,
            top_k=resolved_top_k,
            user_id=user_id,
        )
    except Exception as exc:  # noqa: BLE001 — surfacing all retrieval failures
        logger.exception("RAG retrieve failed")
        yield {"type": "error", "data": f"retrieval_error: {exc}"}
        return

    # Emit retrieved metadata so the frontend can render citation
    # skeletons / paper-attribution before tokens arrive. We don't ship
    # the full chunk text here (each chunk can be 500+ tokens) — the
    # quote in the final citations event is the user-visible passage.
    yield {
        "type": "retrieved",
        "data": [
            {
                "chunk_id": c.chunk_id,
                "paper_id": c.paper_id,
                "page_start": c.page_start,
                "page_end": c.page_end,
            }
            for c in retrieved
        ],
    }

    user_prompt, system_prompt, _output_format = build_rag_prompt(
        query_text, retrieved, paper_id
    )

    # We need the FULL LLM output as a single JSON blob for citation
    # validation - but we want to stream individual text deltas to the
    # client as they arrive for TTFT. Accumulate while yielding.
    accumulated = ""
    tokens_yielded = 0

    llm = LLMInterface()
    try:
        async for chunk in llm.stream_generate_completion(
            prompt=user_prompt,
            system_prompt=system_prompt,
        ):
            accumulated += chunk
            tokens_yielded += 1
            yield {"type": "token", "data": chunk}
    except anthropic.APIStatusError as exc:
        # CRITIQUE-r3.md #1 — `anthropic.RateLimitError` and
        # `anthropic.InternalServerError` inherit from `APIStatusError`,
        # so an unguarded catch swallows real 429s/500s and feeds them
        # through `_classify_anthropic_error` (which only knows how to
        # read the body for SDK-bug-#1258 mid-stream 200 envelopes).
        # Gate on `status_code == 200`: that's the only case where the
        # body carries the actual error type. For real HTTP errors,
        # surface the exception class name (`RateLimitError`, etc.) so
        # the frontend banner can tell the user what to do next.
        if exc.status_code == 200:
            # SDK bug #1258 — mid-stream Anthropic error tunneled through
            # HTTP 200. Read body.error.type for the real classification.
            err_type = _classify_anthropic_error(exc)
            logger.warning(
                "RAG stream Anthropic mid-stream error: type=%s tokens_yielded=%d",
                err_type,
                tokens_yielded,
            )
            yield {
                "type": "error",
                "data": f"upstream_error: {err_type}",
            }
        else:
            # Real HTTP status code (429, 500, 503, 400, ...). Surface
            # the typed exception name so the frontend can distinguish
            # rate-limit from server-error from auth-failure.
            logger.warning(
                "RAG stream Anthropic HTTP %d: %s tokens_yielded=%d",
                exc.status_code,
                type(exc).__name__,
                tokens_yielded,
            )
            yield {
                "type": "error",
                "data": f"upstream_error: {type(exc).__name__}",
            }
        return
    except (
        anthropic.APIConnectionError,
        openai.RateLimitError,
        openai.APIConnectionError,
        openai.InternalServerError,
        openai.APIError,
    ) as exc:
        # Typed pre-stream / mid-stream errors NOT caught by the
        # `APIStatusError` branch above (connection errors lack a
        # status_code; OpenAI's hierarchy doesn't share Anthropic's
        # `APIStatusError` superclass). The `_RETRY_LLM` policy on
        # the open coroutine already exhausted its budget before
        # this surfaces; we don't retry again.
        logger.warning(
            "RAG stream LLM error: %s tokens_yielded=%d",
            type(exc).__name__,
            tokens_yielded,
        )
        yield {
            "type": "error",
            "data": f"upstream_error: {type(exc).__name__}",
        }
        return
    except Exception as exc:  # noqa: BLE001
        # Last-resort catch so a programmer error in the streaming
        # pipeline (e.g. JSON-parsing in the LLM call) doesn't bring
        # down the SSE connection without telling the client.
        logger.exception("RAG stream unexpected error")
        yield {
            "type": "error",
            "data": f"unexpected_error: {type(exc).__name__}: {exc}",
        }
        return

    # Stream complete - parse the accumulated text as the JSON the
    # citation-first prompt instructed the model to emit. If the model
    # refused to emit JSON (or emitted something unparseable), surface
    # an error event rather than half-rendering.
    try:
        parsed = _extract_json_from_response(accumulated)
    except json.JSONDecodeError as exc:
        logger.warning("RAG stream parse failure: %s", exc)
        yield {
            "type": "error",
            "data": "parse_error: LLM did not emit valid JSON",
        }
        return

    retrieved_ids = {c.chunk_id for c in retrieved}
    bad = validate_citations(parsed, retrieved_ids)
    if bad:
        # Hallucinated chunk_id mid-stream — can't return HTTP 502 since
        # headers were flushed at the first `retrieved` event. Surface
        # as a terminal error event; the frontend treats this the same
        # way it treats other terminal errors (Regenerate available).
        logger.warning(
            "RAG stream citation hallucination: bad=%s retrieved=%s",
            bad,
            sorted(retrieved_ids),
        )
        yield {
            "type": "error",
            "data": (
                f"citation_hallucination: LLM emitted chunk_ids "
                f"not in retrieved set: {bad}"
            ),
        }
        return

    # Validation passed — build the typed citations payload and emit it
    # as the terminal event. Same Citation envelope as the JSON endpoint.
    retrieved_by_chunk = {c.chunk_id: c for c in retrieved}
    citations: list[dict[str, Any]] = []
    for c in parsed.get("citations") or []:
        cid = c["chunk_id"]
        retrieved_chunk = retrieved_by_chunk[cid]
        pid = c.get("paper_id")
        if not isinstance(pid, int):
            pid = retrieved_chunk.paper_id
        page = c.get("page")
        if not isinstance(page, int):
            page = retrieved_chunk.page_start
        citations.append(
            {
                "chunk_id": cid,
                "paper_id": pid,
                "page": page,
                "quote": str(c.get("quote", "")),
            }
        )

    yield {"type": "citations", "data": citations}
