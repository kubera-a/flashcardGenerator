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

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from backend.db.database import get_db
from backend.db.schemas import RAGAnswer, RAGQueryRequest
from backend.services import rag_service
from backend.services.rag_service import CitationHallucinationError

logger = logging.getLogger(__name__)

router = APIRouter()


# Hard cap on `top_k` so a runaway client request can't bypass the
# latency budget. The RAG-DECISIONS.md §1 defaults are 3 (Explain) and
# 8 (Ask Library); 20 is the absolute ceiling.
_MAX_TOP_K = 20
_MIN_TOP_K = 1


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
