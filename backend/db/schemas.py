"""Pydantic schemas for API request/response validation."""

from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict

# Locked source enum for R1 (see RAG-DECISIONS.md §3 + CRITIQUE-r1.md #1).
# 'zotero' is reserved for v1.5 — adding it here will surface as a
# Pydantic validation success at the API boundary, but until the schema
# is bumped you'll get a 422 for any client that submits it.
PaperSource = Literal["upload", "bib", "manual"]


class CardStatus(str, Enum):
    """Status of a flashcard in the review workflow."""
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EDITED = "edited"


class RejectionType(str, Enum):
    """Types of reasons for rejecting a card."""
    UNCLEAR = "unclear"
    INCORRECT = "incorrect"
    TOO_COMPLEX = "too_complex"
    DUPLICATE = "duplicate"
    OTHER = "other"


class SourceType(str, Enum):
    """Type of source document."""
    PDF = "pdf"
    MARKDOWN = "markdown"


# Session schemas
class SessionCreate(BaseModel):
    """Schema for creating a new session (used internally)."""
    filename: str
    llm_provider: str = "openai"


class RenameSessionRequest(BaseModel):
    """Schema for renaming a session."""
    display_name: str


class SessionResponse(BaseModel):
    """Schema for session responses."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    filename: str
    display_name: str | None = None
    status: str
    source_type: str = "pdf"
    total_chunks: int
    processed_chunks: int
    llm_provider: str
    created_at: datetime
    completed_at: datetime | None = None
    pdf_metadata: dict | None = None


class SessionWithStats(SessionResponse):
    """Session response with card statistics."""
    card_count: int = 0
    approved_count: int = 0
    rejected_count: int = 0
    pending_count: int = 0


class SessionStatusResponse(BaseModel):
    """Schema for session processing status."""
    id: int
    status: str
    total_chunks: int
    processed_chunks: int
    progress_percent: float


# Card schemas
class CardBase(BaseModel):
    """Base schema for card data."""
    front: str
    back: str
    tags: list[str] = []


class CardCreate(CardBase):
    """Schema for creating a new card."""
    session_id: int
    chunk_index: int = 0


class CardImageResponse(BaseModel):
    """Schema for card image responses."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    original_filename: str
    stored_filename: str
    media_type: str = "image/png"


class CardResponse(BaseModel):
    """Schema for card responses."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    session_id: int
    front: str
    back: str
    tags: list[str]
    status: str
    original_front: str | None = None
    original_back: str | None = None
    chunk_index: int
    created_at: datetime
    reviewed_at: datetime | None = None
    images: list[CardImageResponse] = []


class CardEditRequest(BaseModel):
    """Schema for editing a card."""
    front: str
    back: str
    tags: list[str] | None = None


class CardRejectRequest(BaseModel):
    """Schema for rejecting a card."""
    reason: str
    rejection_type: RejectionType


class CardRejectionResponse(BaseModel):
    """Schema for card rejection records."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    card_id: int
    reason: str
    rejection_type: str
    auto_corrected: bool
    created_at: datetime


class CardWithRejections(CardResponse):
    """Card response with rejection history."""
    rejections: list[CardRejectionResponse] = []


# Prompt schemas
class PromptVersionResponse(BaseModel):
    """Schema for prompt version responses."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    prompt_type: str
    system_prompt: str
    user_prompt_template: str
    version: int
    is_active: bool
    total_cards_generated: int
    approved_cards: int
    rejected_cards: int
    approval_rate: float
    created_at: datetime


class PromptSuggestionResponse(BaseModel):
    """Schema for prompt suggestion responses."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    prompt_version_id: int
    session_id: int
    suggested_system_prompt: str
    suggested_user_prompt_template: str
    reasoning: str
    rejection_patterns: dict
    status: str
    created_at: datetime
    reviewed_at: datetime | None = None


class CurrentPromptsResponse(BaseModel):
    """Schema for current active prompts."""
    generation: PromptVersionResponse | None = None
    validation: PromptVersionResponse | None = None


# Export schemas
class ExportRequest(BaseModel):
    """Schema for export requests."""
    include_tags: bool = True
    deck_name: str | None = None


class ExportResponse(BaseModel):
    """Schema for export responses."""
    filename: str
    card_count: int
    download_url: str


class ExportWithMediaResponse(BaseModel):
    """Schema for export with media files."""
    folder_name: str
    card_count: int
    image_count: int


# Batch operation schemas
class BatchApproveRequest(BaseModel):
    """Schema for batch approve requests."""
    card_ids: list[int]


class BatchRejectRequest(BaseModel):
    """Schema for batch reject requests."""
    card_ids: list[int]
    reason: str
    rejection_type: RejectionType


class BatchOperationResponse(BaseModel):
    """Schema for batch operation responses."""
    processed: int
    failed: int
    message: str


# PDF Preview schemas
class PDFPageThumbnail(BaseModel):
    """Schema for a PDF page thumbnail."""
    page_index: int
    thumbnail: str | None = None  # Base64-encoded image


class PDFChapter(BaseModel):
    """Schema for a PDF chapter/section."""
    title: str
    start_page: int  # 0-based page index
    end_page: int  # 0-based page index (inclusive)
    level: int = 0  # Nesting level (0 = top-level chapter)


class PDFPreviewResponse(BaseModel):
    """Schema for PDF preview response."""
    session_id: int
    filename: str
    page_count: int
    file_size: int
    title: str | None = None
    author: str | None = None
    thumbnails: list[PDFPageThumbnail] = []
    chapters: list[PDFChapter] = []


class StartGenerationRequest(BaseModel):
    """Schema for starting card generation with page selection."""
    page_indices: list[int] | None = None  # If None, use all pages
    chapter_indices: list[int] | None = None  # Select by chapter (overrides page_indices)
    use_native_pdf: bool = True  # Use Claude's native PDF support if available


class ContinueGenerationRequest(BaseModel):
    """Schema for continuing card generation after review."""
    focus_areas: str | None = None  # Optional user guidance on what to focus on
    page_indices: list[int] | None = None  # Optionally specify pages to re-process


# Markdown upload schemas
class MarkdownPreviewResponse(BaseModel):
    """Schema for markdown preview response."""
    session_id: int
    filename: str
    title: str | None = None
    image_count: int
    content_preview: str
    images: list[str]  # List of image filenames


# AnkiConnect schemas
class AnkiConnectExportRequest(BaseModel):
    """Schema for AnkiConnect direct export requests."""
    deck_name: str | None = None
    include_tags: bool = True


class AnkiConnectExportResponse(BaseModel):
    """Schema for AnkiConnect export responses."""
    success: bool
    cards_sent: int
    cards_failed: int
    images_sent: int
    deck_name: str
    errors: list[str] = []


class AnkiConnectStatusResponse(BaseModel):
    """Schema for AnkiConnect availability check."""
    available: bool
    version: int | None = None
    decks: list[str] = []


# ---------- Paper / Chunk schemas (R1) ----------
#
# Pydantic v2 with `model_config = ConfigDict(from_attributes=True)` so
# FastAPI can auto-serialize SQLAlchemy ORM rows. The status-summary
# breakdown is computed in the route handler (not on the ORM), since
# it's a derived field — keeping it off the model avoids tempting
# anyone to persist it.


class PaperCreate(BaseModel):
    """Body for the JSON branch of `POST /api/v1/papers`.

    Used when the user creates a metadata-only Paper (no PDF, no .bib).
    The multipart branch doesn't use this schema — FastAPI parses the
    file via `UploadFile` directly.
    """

    title: str
    authors: str | None = None
    year: int | None = None
    # Strict Literal — Pydantic rejects typos at the boundary so a
    # rogue client can't write `source='zotero'` (reserved for v1.5)
    # or `source='Manual'` (case typo) and silently corrupt the DB.
    # See CRITIQUE-r1.md #1.
    source: PaperSource = "manual"
    source_metadata: dict | None = None
    file_path: str | None = None


class ChunkResponse(BaseModel):
    """One chunk row, as returned by `GET /papers/{id}/chunks` and embedded
    in `PaperWithChunksResponse`.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    paper_id: int
    chunk_index: int
    text: str
    page_start: int | None = None
    page_end: int | None = None
    token_count: int | None = None
    embedding_status: str
    embedding_model_version: str
    created_at: datetime


class _EmbeddingStatusSummary(BaseModel):
    """Per-paper rollup of chunk embedding states."""

    pending: int = 0
    ready: int = 0
    failed: int = 0


class PaperResponse(BaseModel):
    """Paper row + derived fields. Returned by list / create / delete-OK."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    title: str
    authors: str | None = None
    year: int | None = None
    source: str
    source_metadata: dict | None = None
    file_path: str | None = None
    source_session_id: int | None = None
    chunks_count: int = 0
    embedding_status_summary: _EmbeddingStatusSummary = _EmbeddingStatusSummary()
    created_at: datetime
    updated_at: datetime


class PaperWithChunksResponse(PaperResponse):
    """Same as `PaperResponse` plus the full chunks list (no embedding blobs).

    Used by `GET /papers/{id}`. The chunks list can be large (50-page paper
    ≈ 100 chunks); the frontend can paginate via `/papers/{id}/chunks` if
    needed, but the detail view defaults to "everything in one round-trip"
    matching the existing `SessionResponse` precedent.
    """

    chunks: list[ChunkResponse] = []


class PaperListResponse(BaseModel):
    """Envelope for paginated `GET /papers/` results."""

    items: list[PaperResponse]
    total: int
    page: int
    page_size: int


class PaperBibUploadResponse(BaseModel):
    """Response for the `.bib` branch of `POST /api/v1/papers/`.

    A single `.bib` upload may yield N Paper rows (a 50-entry Zotero
    export → 50 papers). Earlier R1 code returned only `items[0]` with
    a singular-Paper `response_model`, silently dropping the rest from
    the response surface. See CRITIQUE-r1.md #2.

    `parse_warnings` surfaces per-entry skips (entries without title,
    malformed entries that bibtexparser couldn't structure). The
    Library UI can render these as a toast / collapsible list.
    """

    items: list[PaperResponse]
    total: int
    parse_warnings: list[str] = []


# ---------- RAG schemas (R2) ----------
#
# Locked shape per RAG-DECISIONS.md §2.3:
#   {answer: str, citations: [{chunk_id, paper_id, page, quote}, ...]}
# Server validates every `citation.chunk_id` is in the retrieved set
# before returning a 200 — see backend/services/rag_service.py.


class RAGQueryRequest(BaseModel):
    """Body for `POST /api/v1/rag/query`.

    - `paper_id` constrains retrieval to a single paper (Explain).
      `None` means cross-library (Ask Library; R2 is the non-streaming
      surface — Ask Library streams in R3).
    - `top_k` overrides the default (3 for single-paper, 8 for
      cross-library). Capped to [1, 20] at the API boundary so a
      runaway query doesn't blow the latency budget.
    """

    query: str
    paper_id: int | None = None
    top_k: int | None = None


class Citation(BaseModel):
    """One citation in a RAG answer.

    Schema mirrors RAG-DECISIONS.md §2.3 exactly. `page` is nullable
    because chunks ingested via R1 don't yet carry page boundaries
    (segment_content is paragraph-bounded, not page-bounded — flagged
    in v1.5 production-deltas).

    `quote` is the model-emitted short verbatim passage that justifies
    the citation; the UI renders it as a chip tooltip / passage-view
    teaser. The full chunk text is fetched by the CitationPanel via
    `paper_id` + `chunk_id`.
    """

    chunk_id: int
    paper_id: int
    page: int | None = None
    quote: str


class RAGAnswer(BaseModel):
    """The body returned by `POST /api/v1/rag/query`."""

    answer: str
    citations: list[Citation]


class RelatedPapersRequest(BaseModel):
    """Body for ``POST /api/v1/papers/related`` (R4).

    The product surface is per-card: the frontend posts
    ``query = card.front + "\\n" + card.back`` and renders the top-3
    related papers. ``top_k`` is optional; defaults to 3 server-side
    (route handler resolves the default, mirroring ``RAGQueryRequest``).
    The cap is the same [1, 20] window as the RAG-query endpoint.
    """

    query: str
    top_k: int | None = None


class RelatedPaperItem(BaseModel):
    """One row in the related-papers response.

    `score` is the aggregated similarity (sum of `1/(1+distance)` across
    every retrieved chunk from this paper) — higher is closer. The UI
    treats it as an opaque ordering signal; humans see "rank 1, 2, 3".

    `best_chunk_id` + `snippet` identify the passage the UI shows in the
    related-paper card. `page_start` is nullable for the same reason
    Citation.page is (R1's chunks don't yet carry page boundaries —
    flagged in v1.5 production-deltas).
    """

    paper_id: int
    title: str
    authors: str | None = None
    year: int | None = None
    score: float
    best_chunk_id: int
    page_start: int | None = None
    snippet: str


class RelatedPapersResponse(BaseModel):
    """Envelope for ``POST /api/v1/papers/related``.

    Envelope (not bare list) so future fields (telemetry, query echo,
    embedding-version pin) can land without breaking clients.
    """

    items: list[RelatedPaperItem]


class RAGChunkWithScore(BaseModel):
    """Internal: one retrieved chunk plus its KNN distance.

    Used by `rag_service.retrieve(...)` -> [RAGChunkWithScore].
    Exposed in the schemas module so the service layer + tests share
    one type. Not in the public OpenAPI surface (lives in service
    code, not on a router).

    `score` is the raw `sqlite-vec` distance — lower is closer (cosine
    or L2 depending on the index). Surface a normalised similarity in
    a future cycle if the frontend needs it.
    """

    chunk_id: int
    paper_id: int
    chunk_index: int
    text: str
    page_start: int | None = None
    page_end: int | None = None
    score: float
