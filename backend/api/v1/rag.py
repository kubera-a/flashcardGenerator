"""RAG query endpoint (R2 — non-streaming).

Endpoint (verbatim from RAG-DECISIONS.md §5):

  - POST /api/v1/rag/query  — embed query, retrieve top-k, generate
    answer with validated citations, return as plain JSON.

Streaming variant (`POST /api/v1/rag/query/stream`, SSE) ships in R3.
Same request body, different response shape. Both will share the
service-layer functions in `backend/services/rag_service.py`.

Validation:
  - Empty/whitespace query → 422.
  - `top_k` clamped to [1, 20]; outside → 422.
  - LLM emits a `chunk_id` not in the retrieved set → 502
    "upstream LLM returned hallucinated citation; please regenerate."
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sse_starlette.sse import EventSourceResponse

from backend.db.database import get_db
from backend.db.schemas import RAGAnswer, RAGQueryRequest
from backend.services import rag_service
from backend.services.rag_constants import MAX_TOP_K, MIN_TOP_K
from backend.services.rag_service import CitationHallucinationError

logger = logging.getLogger(__name__)

router = APIRouter()


# Hard caps on `top_k` are centralised in `backend.services.rag_constants`
# (CRITIQUE-r3.md #14). Local aliases preserved for the existing
# function bodies — switching to the imported names would also work,
# but renames have a habit of getting reverted in cycle-2 fixes.
_MAX_TOP_K = MAX_TOP_K
_MIN_TOP_K = MIN_TOP_K


@router.post("/query", response_model=RAGAnswer)
def query_rag(
    body: RAGQueryRequest,
    db: Session = Depends(get_db),
):
    """RAG query (non-streaming).

    Body:
      - `query` (required): natural-language question.
      - `paper_id` (optional): restrict retrieval to a single paper
        (Explain scope). `None` = cross-library (Ask Library).
      - `top_k` (optional): override the default top-k (3 if
        `paper_id` is set, else 8). Clamped to [1, 20].

    Returns `{answer, citations: [{chunk_id, paper_id, page, quote},
    ...]}`. Every citation is server-validated against the retrieved
    set — the response only lands on the client if validation passed.

    Errors:
      - 422 if `query` is empty/whitespace or `top_k` is out of range.
      - 502 if the upstream LLM hallucinated a `chunk_id`.
    """
    query_text = (body.query or "").strip()
    if not query_text:
        # FastAPI's default validation would have caught a missing
        # field but accepts an empty string. Reject explicitly so the
        # client sees the same shape as other validation errors.
        raise HTTPException(
            status_code=422,
            detail="`query` must be a non-empty string",
        )

    if body.top_k is not None:
        if not (_MIN_TOP_K <= body.top_k <= _MAX_TOP_K):
            raise HTTPException(
                status_code=422,
                detail=f"`top_k` must be between {_MIN_TOP_K} and {_MAX_TOP_K}",
            )

    try:
        return rag_service.query(
            db=db,
            query_text=query_text,
            paper_id=body.paper_id,
            top_k=body.top_k,
        )
    except CitationHallucinationError as exc:
        logger.warning(
            "Returning 502 for hallucinated citation; bad=%s", exc.bad_chunk_ids
        )
        raise HTTPException(
            status_code=502,
            detail=(
                "Upstream LLM returned a citation that wasn't in the "
                "retrieved set. Please regenerate."
            ),
        )


def _validate_stream_body(body: RAGQueryRequest) -> str:
    """Mirror `query_rag`'s request validation so the streaming route
    fails fast on bad input BEFORE the SSE connection opens.

    Once an `EventSourceResponse` is returned to FastAPI, the response
    headers have been written - we can no longer return a 422. Reject
    here, return cleaned `query_text` to the caller.

    Raises:
        HTTPException: 422 on empty query / out-of-range top_k.
    """
    query_text = (body.query or "").strip()
    if not query_text:
        raise HTTPException(
            status_code=422,
            detail="`query` must be a non-empty string",
        )
    if body.top_k is not None:
        if not (_MIN_TOP_K <= body.top_k <= _MAX_TOP_K):
            raise HTTPException(
                status_code=422,
                detail=f"`top_k` must be between {_MIN_TOP_K} and {_MAX_TOP_K}",
            )
    return query_text


@router.post("/query/stream")
async def query_rag_stream(
    body: RAGQueryRequest,
    db: Session = Depends(get_db),
):
    """RAG query (SSE streaming).

    Identical request body to `/query`. Returns `text/event-stream`
    with the following event sequence:

      event: retrieved
      data: [{chunk_id, paper_id, page_start, page_end}, ...]

      event: token
      data: "<text chunk>"           (zero or more)

      event: citations
      data: [{chunk_id, paper_id, page, quote}, ...]

    OR (terminal on failure):

      event: error
      data: "<short message>"

    All `data` payloads are JSON-encoded so the consumer can do
    `JSON.parse(ev.data)` uniformly. The empty-retrieval case still
    emits `retrieved` (empty array) and a terminal `citations` (empty
    array) - it doesn't short-circuit to silence.

    Errors:
      - 422 if `query` is empty/whitespace or `top_k` is out of range
        (returned BEFORE the SSE handshake so the client can fall back
        without parsing event frames).
      - Mid-stream and citation-validation failures are NOT HTTP errors
        (headers already flushed). They surface as `event: error`.
    """
    query_text = _validate_stream_body(body)

    async def _event_source():
        async for event in rag_service.query_stream(
            db=db,
            query_text=query_text,
            paper_id=body.paper_id,
            top_k=body.top_k,
        ):
            # `EventSourceResponse` consumes a dict-of-frames; we emit
            # one dict per service-layer event with `event` and `data`
            # keys. `json.dumps` is the right serializer because every
            # consumer (browser, TestClient.iter_lines) parses with
            # JSON.parse / json.loads.
            yield {
                "event": event["type"],
                "data": json.dumps(event["data"]),
            }

    # `ping=15` matches sse-starlette's default keep-alive interval to
    # keep proxies (nginx, Cloudflare) from severing idle connections
    # mid-stream. `media_type` defaults to text/event-stream.
    return EventSourceResponse(_event_source(), ping=15)
