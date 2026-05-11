"""Paper / library API endpoints (R1).

Endpoints (verbatim from `RAG-DECISIONS.md` §5):

  - POST   /api/v1/papers/         — upload PDF/.bib OR create metadata-only
  - GET    /api/v1/papers/         — paginated list with search + source filter
  - GET    /api/v1/papers/{id}     — detail with full chunks list
  - DELETE /api/v1/papers/{id}     — 204, cascades to chunks + embeddings
  - GET    /api/v1/papers/{id}/chunks — chunks-only (lighter than detail)

The `POST` route accepts two request shapes (Content-Type sniff):

  - `multipart/form-data` with a `file` field → file upload (PDF or .bib)
  - `application/json` body → metadata-only Paper

This dual-shape pattern is locked in RAG-DECISIONS §5 row 1. A split
endpoint (`/upload` vs `/`) was rejected because it would have split
the client API surface for what is logically one operation.
"""

from __future__ import annotations

from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from pydantic import ValidationError
from sqlalchemy.orm import Session

from backend.db.database import get_db
from backend.db.models import Chunk, Paper
from backend.db.schemas import (
    ChunkResponse,
    PaperBibUploadResponse,
    PaperCreate,
    PaperListResponse,
    PaperResponse,
    PaperWithChunksResponse,
    RelatedPaperItem,
    RelatedPapersRequest,
    RelatedPapersResponse,
    _EmbeddingStatusSummary,
)
from backend.services import paper_service, rag_service
from backend.services.rag_constants import (
    DEFAULT_TOP_K_SINGLE_PAPER,
    MAX_TOP_K,
    MIN_TOP_K,
)

router = APIRouter()


async def _handle_file_upload(db: Session, file: Any) -> dict[str, Any]:
    """Dispatch an uploaded file to the right service function.

    Used by both `POST /` (multipart branch) and `POST /upload` (alias).
    Sniffs filename suffix and content-type to decide PDF vs `.bib`.

    Returns either a single-paper dict (PDF branch) or a multi-paper
    `PaperBibUploadResponse`-shaped dict (`.bib` branch). The route's
    `response_model=Union[PaperResponse, PaperBibUploadResponse]`
    surfaces the union to clients. See CRITIQUE-r1.md #2.

    Raises HTTPException(400) if a .bib upload has no parseable entries
    AND no parse warnings (a true zero-content file). If parse warnings
    exist but no papers landed, returns a `PaperBibUploadResponse` with
    empty `items` and the warnings populated so the client can show
    them.
    """
    filename = (file.filename or "").lower()
    ct = (file.content_type or "").lower()
    if filename.endswith(".bib") or "bibtex" in ct:
        bib_text = (await file.read()).decode("utf-8", errors="replace")
        papers, parse_warnings = paper_service.create_paper_from_bib(
            db, bib_text
        )
        if not papers and not parse_warnings:
            # Truly empty / no entries at all — preserve the 400 contract
            # from the original implementation.
            raise HTTPException(
                status_code=400, detail="No parseable entries in .bib file"
            )
        return {
            "items": [_paper_to_response(db, p) for p in papers],
            "total": len(papers),
            "parse_warnings": parse_warnings,
        }
    paper = paper_service.create_paper_from_pdf(db, file)
    return _paper_to_response(db, paper)


def _paper_to_response(db: Session, paper: Paper) -> dict[str, Any]:
    """Build the response dict for a Paper, including derived fields.

    `chunks_count` and `embedding_status_summary` are derived from the
    `chunks` collection. We compute them in Python (not SQL) because the
    list endpoint deals with ~20 papers per page — the N+1 cost is
    acceptable for v1. A future GROUP BY pre-aggregation is flagged in
    production-deltas.
    """
    chunks = list(paper.chunks or [])
    summary = _EmbeddingStatusSummary()
    for c in chunks:
        if c.embedding_status == "ready":
            summary.ready += 1
        elif c.embedding_status == "failed":
            summary.failed += 1
        else:
            summary.pending += 1

    return {
        "id": paper.id,
        "user_id": paper.user_id,
        "title": paper.title,
        "authors": paper.authors,
        "year": paper.year,
        "source": paper.source,
        "source_metadata": paper.source_metadata,
        "file_path": paper.file_path,
        "source_session_id": paper.source_session_id,
        "chunks_count": len(chunks),
        "embedding_status_summary": summary,
        "created_at": paper.created_at,
        "updated_at": paper.updated_at,
    }


# ---------- POST / ----------


@router.post(
    "/",
    response_model=PaperResponse | PaperBibUploadResponse,
)
async def create_paper(
    request: Request,
    db: Session = Depends(get_db),
):
    """Create a new Paper. Accepts multipart upload OR JSON metadata body.

    Routing logic:

      - `Content-Type: multipart/form-data` → consume `file` field.
        If filename ends `.bib` (or content type is `text/x-bibtex`),
        treat as a `.bib` and parse via `bibtexparser`. Response shape
        is `PaperBibUploadResponse` (list of papers + parse warnings).
        Otherwise treat as a PDF and run through the full ingest path
        — response shape is `PaperResponse` (singular).
      - JSON body → `PaperCreate` schema; no file, no chunks. Response
        shape is `PaperResponse` (singular).

    The polymorphic response was introduced in CRITIQUE-r1.md #2 fix
    (Cycle 1) — earlier R1 silently dropped all-but-first paper from
    `.bib` multi-entry uploads.
    """
    content_type = request.headers.get("content-type", "")

    if content_type.startswith("multipart/"):
        # FastAPI's `File(...)` parses the `file` field out of the form.
        # We can't depend-inject `UploadFile` here because the route
        # signature has to be Request-typed for the JSON branch; instead
        # we await `request.form()` and pull `file` manually.
        form = await request.form()
        file = form.get("file")
        if file is None or not hasattr(file, "filename"):
            raise HTTPException(
                status_code=400, detail="multipart/form-data must include `file`"
            )
        return await _handle_file_upload(db, file)

    # JSON metadata branch
    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid JSON: {exc}")

    try:
        meta = PaperCreate.model_validate(body)
    except ValidationError as exc:
        # Map Pydantic's ValidationError to a 422 response so the
        # OpenAPI semantics match the rest of FastAPI's body-validated
        # routes. The default behaviour without this catch is a 500
        # because the validation happens inside the route body.
        raise HTTPException(status_code=422, detail=exc.errors())

    paper = paper_service.create_paper_from_metadata(db, meta.model_dump())
    return _paper_to_response(db, paper)


# ---------- POST /upload (explicit alias) ----------
#
# Defensive: some clients (curl, older fetch polyfills) struggle with
# the dual-shape POST /. This alias accepts only multipart. Kept thin —
# delegates to the service layer the same way the unified route does.


@router.post(
    "/upload",
    response_model=PaperResponse | PaperBibUploadResponse,
)
async def upload_paper(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """Multipart-only upload alias for POST /.

    Same polymorphic response shape as POST / (PDF → PaperResponse,
    `.bib` → PaperBibUploadResponse). See CRITIQUE-r1.md #2.
    """
    return await _handle_file_upload(db, file)


# ---------- GET / ----------


@router.get("/", response_model=PaperListResponse)
def list_papers_endpoint(
    page: int = 1,
    page_size: int = 20,
    search: str | None = None,
    source: str | None = None,
    db: Session = Depends(get_db),
):
    """Paginated list of Papers for the (implicit v1) single user."""
    result = paper_service.list_papers(
        db, page=page, page_size=page_size, search=search, source=source
    )
    return {
        "items": [_paper_to_response(db, p) for p in result["items"]],
        "total": result["total"],
        "page": result["page"],
        "page_size": result["page_size"],
    }


# ---------- POST /related ----------
#
# Declared BEFORE `/{paper_id}` so FastAPI's path matcher resolves
# `/related` here rather than treating "related" as a `paper_id` int
# (which it can't parse). Same precedent as `/upload`'s placement above.


@router.post("/related", response_model=RelatedPapersResponse)
def find_related_papers_endpoint(
    body: RelatedPapersRequest,
    db: Session = Depends(get_db),
):
    """Find papers most related to `query`.

    Per RAG-DECISIONS §5 row 8 (`POST /papers/related`). Body:

      - `query` (required): natural-language query, typically the
        card.front + card.back concatenation.
      - `top_k` (optional): number of papers to return. Defaults to 3
        (matching the Explain affordance's chunk-top_k). Clamped to
        [1, 20] for parity with `/rag/query`.

    Returns `{items: [{paper_id, title, authors, year, score,
    best_chunk_id, page_start, snippet}, ...]}` ordered by aggregated
    similarity (descending — closest first).

    Errors:
      - 422 if `query` is empty/whitespace or `top_k` is out of range.

    Encoded-URLs note: no user-supplied content is interpolated into
    the URL path here — body parsing handles validation. The audit
    pass in REVIEW-R4-hardening.md §5 confirms the same for the
    related-papers endpoint and all R2-R3 RAG endpoints.
    """
    query_text = (body.query or "").strip()
    if not query_text:
        raise HTTPException(
            status_code=422,
            detail="`query` must be a non-empty string",
        )

    if body.top_k is not None and not (MIN_TOP_K <= body.top_k <= MAX_TOP_K):
        raise HTTPException(
            status_code=422,
            detail=f"`top_k` must be between {MIN_TOP_K} and {MAX_TOP_K}",
        )

    resolved_top_k = body.top_k if body.top_k is not None else DEFAULT_TOP_K_SINGLE_PAPER
    items = rag_service.find_related_papers(
        db=db,
        query=query_text,
        top_k=resolved_top_k,
    )
    return RelatedPapersResponse(
        items=[RelatedPaperItem(**item) for item in items],
    )


# ---------- GET /{id} ----------


@router.get("/{paper_id}", response_model=PaperWithChunksResponse)
def get_paper_endpoint(paper_id: int, db: Session = Depends(get_db)):
    """Paper detail with the full chunks list."""
    paper = paper_service.get_paper(db, paper_id)
    resp = _paper_to_response(db, paper)
    resp["chunks"] = [ChunkResponse.model_validate(c) for c in paper.chunks]
    return resp


# ---------- DELETE /{id} ----------


@router.delete("/{paper_id}", status_code=204)
def delete_paper_endpoint(paper_id: int, db: Session = Depends(get_db)):
    """Delete a Paper; cascade to chunks (FK) and chunk_embeddings (trigger)."""
    paper_service.delete_paper(db, paper_id)
    return Response(status_code=204)


# ---------- GET /{id}/chunks ----------


@router.get("/{paper_id}/chunks", response_model=list[ChunkResponse])
def list_chunks_endpoint(paper_id: int, db: Session = Depends(get_db)):
    """Just the chunks — useful when the caller already has the Paper metadata."""
    # Verifies the paper exists (404 if not), then returns its chunks.
    paper_service.get_paper(db, paper_id)
    chunks = (
        db.query(Chunk)
        .filter(Chunk.paper_id == paper_id)
        .order_by(Chunk.chunk_index.asc())
        .all()
    )
    return [ChunkResponse.model_validate(c) for c in chunks]
