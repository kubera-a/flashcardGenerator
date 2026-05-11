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

from backend.db.models import Chunk, Paper
from backend.db.schemas import Citation, RAGAnswer, RAGChunkWithScore
from backend.services.rag_constants import (
    BIT_QUANTIZATION_RESCORE_FACTOR,
    DEFAULT_TOP_K_CROSS_LIBRARY,
    DEFAULT_TOP_K_SINGLE_PAPER,
    PAPER_ID_OVERFETCH_MAX,
    PAPER_ID_OVERFETCH_MULTIPLIER,
    RELATED_PAPERS_OVERFETCH_MULTIPLIER,
)
from backend.services.rag_prompts import build_rag_prompt
from config import settings as _settings
from modules.embedding_interface import EmbeddingInterface
from modules.llm_interface import LLMInterface, _extract_json_from_response

logger = logging.getLogger(__name__)


# Re-export the tuning knobs from the new centralised module so existing
# imports (`from backend.services.rag_service import DEFAULT_TOP_K_*`)
# continue to work — CRITIQUE-r3.md #14 carved out a single source of
# truth in `rag_constants.py`. The re-exports below are a deprecation-
# free way to migrate while keeping public references stable.
__all__ = [
    "DEFAULT_TOP_K_SINGLE_PAPER",
    "DEFAULT_TOP_K_CROSS_LIBRARY",
    "PAPER_ID_OVERFETCH_MULTIPLIER",
    "PAPER_ID_OVERFETCH_MAX",
    "CitationHallucinationError",
    "validate_citations",
    "retrieve",
    "generate_answer",
    "query",
    "query_stream",
    "find_related_papers",
]


def _use_bit_quantization() -> bool:
    """Read the `USE_BIT_QUANTIZATION` flag at call-time, not import-time.

    Indirection exists so tests can monkeypatch ``config.settings.USE_BIT_QUANTIZATION``
    after this module has already been imported. Reading the flag at
    each ``retrieve`` invocation costs one attribute lookup; the
    alternative (capture-at-import) would require restarting the
    interpreter between tests.

    Per RAG-DECISIONS §2.2, the flag is the documented escape hatch for
    the 50K-250K corpus range. It stays OFF by default in v1 — flipping
    it requires populating the ``chunk_embeddings_bit`` companion table
    (a v1.5 operational chore — see ROADMAP-RAG R4).
    """
    return bool(getattr(_settings, "USE_BIT_QUANTIZATION", False))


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

    # USE_BIT_QUANTIZATION escape hatch (RAG-DECISIONS §2.2). When the
    # flag is on, the bit-quantized companion table is the coarse
    # first-stage filter and the float32 `chunk_embeddings` is the
    # fine rescore. 3x is the canonical Qdrant rescore factor
    # (preserves 98.47% recall@10 in their benchmark). When off, the
    # float32 path is the single round-trip — no perf cost beyond an
    # attribute lookup.
    # CRITIQUE-r4-cycle2 #2 — when init_db detected a populate gap (bit
    # table under-populated relative to the float table) we short-circuit
    # to the float32 path and skip the bit MATCH entirely. This is the
    # fast-path for the "flag flipped on an existing corpus, backfill
    # hasn't run yet" deployment case — one round-trip instead of two.
    # The per-query fallback below still catches the residual case
    # where the gap is partial (some chunks in bit, some not).
    from backend.db import database as _db
    bit_gap = bool(getattr(_db, "BIT_POPULATE_GAP_DETECTED", False))

    if _use_bit_quantization() and not bit_gap:
        rows = _retrieve_bit_quantized(
            db,
            query_bytes=query_bytes,
            top_k=top_k,
            knn_k=knn_k,
            user_id=user_id,
            paper_id=paper_id,
        )
        # CRITIQUE-r4 #1 — bit-quantization populate gap (runtime guard).
        #
        # Even after the init_db short-circuit above, the bit table can
        # be partially populated (some chunks indexed, some not — e.g.,
        # an ongoing backfill or a partial ingest race). When the bit
        # MATCH returns zero rows we fall back to the float32 path so
        # the user still sees results. This per-query check is the
        # second guard; init_db's BIT_POPULATE_GAP_DETECTED is the first.
        if not rows:
            float_rows = _retrieve_float32(
                db,
                query_bytes=query_bytes,
                top_k=top_k,
                knn_k=knn_k,
                user_id=user_id,
                paper_id=paper_id,
            )
            if float_rows:
                logger.warning(
                    "Bit-quantization path returned zero rows but float32 "
                    "returned %d. Falling back. The chunk_embeddings_bit "
                    "table is likely under-populated — run the v1.5 "
                    "backfill (see REVIEW-R4-hardening.md §13).",
                    len(float_rows),
                )
                rows = float_rows
    else:
        rows = _retrieve_float32(
            db,
            query_bytes=query_bytes,
            top_k=top_k,
            knn_k=knn_k,
            user_id=user_id,
            paper_id=paper_id,
        )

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


def _retrieve_float32(
    db: Session,
    *,
    query_bytes: bytes,
    top_k: int,
    knn_k: int,
    user_id: int,
    paper_id: int | None,
):
    """Float32 single-stage KNN: MATCH `chunk_embeddings`, JOIN, filter, LIMIT.

    The default path — used when ``USE_BIT_QUANTIZATION`` is false. See
    ``retrieve()``'s docstring for the JOIN-side filter rationale.
    """
    return db.execute(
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


def _retrieve_bit_quantized(
    db: Session,
    *,
    query_bytes: bytes,
    top_k: int,
    knn_k: int,
    user_id: int,
    paper_id: int | None,
):
    """Two-stage retrieval: coarse bit-table MATCH, then float32 rescore.

    Per RAG-DECISIONS §2.2 and the Qdrant benchmark, bit quantization
    preserves 98.47% recall@10 with 32x less storage when paired with
    a float32 rescore on the top-N candidates. The trade-off:

      - Stage 1: ``chunk_embeddings_bit`` (1 bit/dim, 192 B/vector) for
        the broad top-(top_k * RESCORE_FACTOR) shortlist. The
        ``embedding`` column expects a bit-vector payload (the
        ``vec_quantize_binary`` helper or pre-quantized bytes from a
        backfill pass). We bind the float32 ``query_bytes`` directly
        and let sqlite-vec quantize it server-side — vec0's bit-MATCH
        accepts both shapes since 0.1.9.
      - Stage 2: rerank the shortlist's chunk_ids against the float32
        ``chunk_embeddings`` table for the final ordered top_k.

    The rescore is implemented as a single SQL with a CTE so we keep
    the round-trip count at one (same network cost as the float32
    path). For v1's <=50K-chunk corpus the bit path is purely a
    storage-bytes optimization — recall is preserved and latency is
    roughly equivalent. At 50K-250K it's the documented escape hatch.
    """
    coarse_k = max(top_k * BIT_QUANTIZATION_RESCORE_FACTOR, knn_k)
    coarse_k = min(coarse_k, PAPER_ID_OVERFETCH_MAX)

    # `vec_quantize_binary(:qvec)` converts the float32 query vector to
    # the bit-quantized form vec0 expects for a MATCH against a `bit[N]`
    # column. Without it the MATCH raises:
    #   "Query vector for the 'embedding' column is expected to be of
    #    type bit, but a float32 vector was provided."
    # The float32 rescore stage MATCH-es `chunk_embeddings.embedding`
    # (float column) with the raw float32 bytes — different binding.
    return db.execute(
        sql_text(
            """
            WITH coarse AS (
                SELECT chunk_id
                FROM chunk_embeddings_bit
                WHERE embedding MATCH vec_quantize_binary(:qvec) AND k = :coarse_k
            )
            SELECT
                ce.chunk_id,
                ce.distance,
                c.paper_id,
                c.chunk_index,
                c.text,
                c.page_start,
                c.page_end
            FROM chunk_embeddings ce
            JOIN coarse ON coarse.chunk_id = ce.chunk_id
            JOIN chunks c ON c.id = ce.chunk_id
            WHERE ce.embedding MATCH :qvec AND ce.k = :coarse_k
              AND c.user_id = :user_id
              AND c.embedding_status = 'ready'
              AND (:paper_id IS NULL OR c.paper_id = :paper_id)
            ORDER BY ce.distance
            LIMIT :top_k
            """
        ),
        {
            "qvec": query_bytes,
            "coarse_k": coarse_k,
            "user_id": user_id,
            "paper_id": paper_id,
            "top_k": top_k,
        },
    ).all()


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


# ---------- R4 Find-related-papers surface ----------
#
# `find_related_papers` powers the per-card "Find related papers" button
# in the Review UI. The product surface is "top-N papers" (not top-N
# chunks), so the implementation:
#
#   1. Embeds the query (card.front + card.back).
#   2. Over-fetches from vec0 to see many chunks per paper.
#   3. Aggregates chunk scores by paper_id (sum of per-chunk
#      similarities — see Section 5 of REVIEW-R4-hardening.md for the
#      sum-vs-max trade-off).
#   4. Returns the top-N papers ordered by aggregated score, each with
#      a `best_chunk` carve-out for the snippet the UI shows.
#
# No new prompt template, no LLM call — this is retrieval-only.


def find_related_papers(
    db: Session,
    query: str,
    top_k: int = DEFAULT_TOP_K_SINGLE_PAPER,
    user_id: int = 1,
) -> list[dict]:
    """Return the top-N papers most relevant to `query`.

    Aggregates per-chunk KNN similarities into paper-level scores. The
    returned shape mirrors `RelatedPaperItem` in schemas:

        {
            paper_id, title, authors, year,
            score,            # aggregated similarity (higher == closer)
            best_chunk_id,    # the chunk that contributed the most
            page_start,       # page of the best chunk (nullable)
            snippet,          # text of the best chunk, truncated
        }

    The over-fetch is `RELATED_PAPERS_OVERFETCH_MULTIPLIER * top_k`
    capped at `PAPER_ID_OVERFETCH_MAX` so a top_k=20 query still hits
    the same global ceiling as `retrieve()` — we want lots of chunks
    per paper to give aggregation a stable signal.

    Args:
        db: Active SQLAlchemy session.
        query: Natural-language query — typically `card.front + "\\n" +
            card.back`. Whitespace-only queries return an empty list
            without an API call.
        top_k: Number of papers to return. Clamped at the API boundary.
        user_id: Multi-user owner filter; default 1 in v1.

    Returns:
        Up to `top_k` dicts (fewer if the corpus is smaller). Empty
        list if the query is whitespace, the corpus has no ready
        embeddings, or every retrieved chunk's paper has been deleted
        between embedding and query (defensive — should not happen).
    """
    if not query.strip():
        return []

    # Embed the query — one row in the batch.
    embed_client = EmbeddingInterface(provider="openai")
    [query_vec] = embed_client.embed([query])
    query_bytes = _serialize_query_vector(query_vec)

    # Over-fetch enough chunks that aggregation is stable across
    # papers with varying chunk counts. Capped to keep the SQL scan
    # bounded at the route-cap upper bound (top_k=20 -> 600 -> 400).
    knn_k = min(
        top_k * RELATED_PAPERS_OVERFETCH_MULTIPLIER,
        PAPER_ID_OVERFETCH_MAX,
    )

    # Single round-trip: vec0 MATCH + JOIN to chunks + JOIN to papers
    # for the title/authors/year that the UI needs. The same JOIN-side
    # `embedding_status='ready'` invariant from `retrieve()` applies.
    rows = db.execute(
        sql_text(
            """
            SELECT
                ce.chunk_id,
                ce.distance,
                c.paper_id,
                c.text,
                c.page_start,
                p.title,
                p.authors,
                p.year
            FROM chunk_embeddings ce
            JOIN chunks c ON c.id = ce.chunk_id
            JOIN papers p ON p.id = c.paper_id
            WHERE ce.embedding MATCH :qvec AND ce.k = :knn_k
              AND c.user_id = :user_id
              AND c.embedding_status = 'ready'
            ORDER BY ce.distance
            """
        ),
        {
            "qvec": query_bytes,
            "knn_k": knn_k,
            "user_id": user_id,
        },
    ).all()

    # Aggregate by paper_id. Sum-of-similarities rewards papers with
    # multiple relevant passages (better paper-level signal than
    # max-only); the per-paper `best_chunk_*` carve-out preserves the
    # strongest passage for the UI snippet.
    agg: dict[int, dict] = {}
    for row in rows:
        # Convert raw distance to a [0, 1] similarity so the aggregation
        # sums increasing magnitudes. sqlite-vec returns L2 / cosine
        # distance depending on the column type; either way `1/(1+d)`
        # is monotone in similarity.
        similarity = 1.0 / (1.0 + float(row.distance))
        entry = agg.get(row.paper_id)
        if entry is None:
            entry = {
                "paper_id": row.paper_id,
                "title": row.title,
                "authors": row.authors,
                "year": row.year,
                "score": 0.0,
                "best_chunk_id": row.chunk_id,
                "best_chunk_distance": float(row.distance),
                "page_start": row.page_start,
                "snippet": _truncate_snippet(row.text),
            }
            agg[row.paper_id] = entry
        entry["score"] += similarity
        # Track the strongest chunk (smallest distance) for the snippet.
        if float(row.distance) < entry["best_chunk_distance"]:
            entry["best_chunk_id"] = row.chunk_id
            entry["best_chunk_distance"] = float(row.distance)
            entry["page_start"] = row.page_start
            entry["snippet"] = _truncate_snippet(row.text)

    # Order by aggregated score (descending) and pick top_k.
    ranked = sorted(agg.values(), key=lambda e: -e["score"])[:top_k]

    # Drop the internal `best_chunk_distance` from the response — it's
    # only used for the snippet selection above.
    return [
        {
            "paper_id": e["paper_id"],
            "title": e["title"],
            "authors": e["authors"],
            "year": e["year"],
            "score": round(e["score"], 6),
            "best_chunk_id": e["best_chunk_id"],
            "page_start": e["page_start"],
            "snippet": e["snippet"],
        }
        for e in ranked
    ]


# Snippet shown in the related-papers UI card. ~300 chars is enough
# for a sentence or two but small enough that the popover doesn't
# dominate the card. A future v1.5 deeper-look-up affordance can fetch
# the full chunk text via `GET /papers/{id}/chunks` if needed.
_SNIPPET_MAX_CHARS = 300


def _truncate_snippet(text: str) -> str:
    """Truncate a chunk's text for the related-papers card snippet."""
    if not text:
        return ""
    text = text.strip()
    if len(text) <= _SNIPPET_MAX_CHARS:
        return text
    return text[: _SNIPPET_MAX_CHARS - 1].rstrip() + "…"
