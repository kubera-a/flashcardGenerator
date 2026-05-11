"""SQLAlchemy ORM models for the flashcard generator."""

from datetime import UTC, datetime
from enum import Enum as PyEnum
from typing import Optional

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _utc_now() -> datetime:
    """Naive datetime in UTC — replaces `datetime.utcnow` (deprecated in Py 3.12).

    SQLite's native ``DATETIME`` column doesn't preserve timezone info —
    SQLAlchemy's SQLite dialect strips offsets at INSERT time and returns
    naive datetimes on SELECT, even when the column is declared
    ``DateTime(timezone=True)``. Returning a TZ-aware value here would
    create an asymmetric write/read contract (write aware, read naive)
    that throws ``TypeError`` the first time application code compared
    a stored timestamp against another aware datetime.

    To keep the round-trip honest, we produce a *naive* value in UTC.
    By convention, all timestamps in this codebase are UTC; readers must
    treat ``tzinfo=None`` as "implicit UTC", not "local time". The
    deprecation of ``datetime.utcnow`` is sidestepped by going through
    ``datetime.now(UTC).replace(tzinfo=None)``.

    See CRITIQUE-r0.md finding #C1 (Cycle 2 — corrects the half-fix from
    Cycle 1's #7).
    """
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    """Base class for all models."""
    pass


class CardStatus(str, PyEnum):
    """Status of a flashcard in the review workflow."""
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EDITED = "edited"


class SessionStatus(str, PyEnum):
    """Status of a card generation session."""
    PENDING = "pending"  # Uploaded but not started
    PROCESSING = "processing"
    READY = "ready"
    REVIEWING = "reviewing"
    FINALIZED = "finalized"
    FAILED = "failed"


class SourceType(str, PyEnum):
    """Type of source document."""
    PDF = "pdf"
    MARKDOWN = "markdown"


class PromptType(str, PyEnum):
    """Type of prompt (generation or validation)."""
    GENERATION = "generation"
    VALIDATION = "validation"


class Session(Base):
    """Represents a PDF/markdown upload and card generation session."""
    __tablename__ = "sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    file_path: Mapped[str] = mapped_column(String(500))
    source_type: Mapped[str] = mapped_column(
        String(50), default=SourceType.PDF.value
    )
    pdf_metadata: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(
        String(50), default=SessionStatus.PROCESSING.value
    )
    total_chunks: Mapped[int] = mapped_column(Integer, default=0)
    processed_chunks: Mapped[int] = mapped_column(Integer, default=0)
    llm_provider: Mapped[str] = mapped_column(String(50), default="openai")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # Foreign key to prompt version used for this session
    prompt_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("prompt_versions.id"), nullable=True
    )

    # Relationships
    cards: Mapped[list["Card"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )
    prompt_version: Mapped[Optional["PromptVersion"]] = relationship()


class Card(Base):
    """Represents a single flashcard."""
    __tablename__ = "cards"

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("sessions.id"))
    front: Mapped[str] = mapped_column(Text)
    back: Mapped[str] = mapped_column(Text)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(50), default=CardStatus.PENDING.value)
    original_front: Mapped[str | None] = mapped_column(Text, nullable=True)
    original_back: Mapped[str | None] = mapped_column(Text, nullable=True)
    chunk_index: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # Relationships
    session: Mapped["Session"] = relationship(back_populates="cards")
    rejections: Mapped[list["CardRejection"]] = relationship(
        back_populates="card", cascade="all, delete-orphan"
    )
    images: Mapped[list["CardImage"]] = relationship(
        back_populates="card", cascade="all, delete-orphan"
    )


class CardImage(Base):
    """Represents an image associated with a flashcard."""
    __tablename__ = "card_images"

    id: Mapped[int] = mapped_column(primary_key=True)
    card_id: Mapped[int] = mapped_column(ForeignKey("cards.id"))
    session_id: Mapped[int] = mapped_column(ForeignKey("sessions.id"))
    original_filename: Mapped[str] = mapped_column(String(500))
    stored_filename: Mapped[str] = mapped_column(String(500))
    media_type: Mapped[str] = mapped_column(String(100), default="image/png")
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    # Relationships
    card: Mapped["Card"] = relationship(back_populates="images")


class CardRejection(Base):
    """Records a rejection event for a card with the user's reasoning."""
    __tablename__ = "card_rejections"

    id: Mapped[int] = mapped_column(primary_key=True)
    card_id: Mapped[int] = mapped_column(ForeignKey("cards.id"))
    reason: Mapped[str] = mapped_column(Text)
    rejection_type: Mapped[str] = mapped_column(String(50))
    auto_corrected: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    # Relationships
    card: Mapped["Card"] = relationship(back_populates="rejections")


class PromptVersion(Base):
    """Stores versions of prompts used for card generation/validation."""
    __tablename__ = "prompt_versions"

    id: Mapped[int] = mapped_column(primary_key=True)
    prompt_type: Mapped[str] = mapped_column(String(50))
    system_prompt: Mapped[str] = mapped_column(Text)
    user_prompt_template: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    parent_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("prompt_versions.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    # Performance metrics
    total_cards_generated: Mapped[int] = mapped_column(Integer, default=0)
    approved_cards: Mapped[int] = mapped_column(Integer, default=0)
    rejected_cards: Mapped[int] = mapped_column(Integer, default=0)
    approval_rate: Mapped[float] = mapped_column(Float, default=0.0)

    # Relationships
    suggestions: Mapped[list["PromptSuggestion"]] = relationship(
        back_populates="prompt_version"
    )


class Paper(Base):
    """A long-lived paper in the user's library, ingested via PDF or .bib.

    Lifecycle is independent of `Session`: a `Session` is the short-lived
    record of one card-generation run, but the same `Paper` may be
    referenced by zero, one, or many `Session`s over time as the user
    re-runs card-gen on the same paper with evolving prompts.

    Schema decisions (locked in `RAG-DECISIONS.md` §3):

      - `user_id INTEGER NOT NULL DEFAULT 1` — forward-compat with the
        v1.5 multi-user migration. Existing single-user installs read
        `1` transparently.
      - `source_session_id` is a *nullable* FK to `sessions(id)` with
        `ON DELETE SET NULL`. Deleting a card-gen session leaves the
        Paper intact (the user still wants their library); the Paper
        just "forgets" which session originally uploaded it.
      - `file_path` is nullable — `.bib` ingest produces metadata-only
        papers with no PDF on disk.
    """
    __tablename__ = "papers"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    title: Mapped[str] = mapped_column(Text)
    # Comma-separated or JSON array of author names. Kept as TEXT so a
    # `.bib` ingest can dump the original verbatim; structured-query
    # later if needed.
    authors: Mapped[str | None] = mapped_column(Text, nullable=True)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 'upload' | 'bib' | 'manual' — shipped set as of R1.
    # 'zotero' is reserved for v1.5 but is NOT yet a valid value (no
    # writer code path produces it). The set is enforced at the API
    # boundary by a Pydantic `Literal` in `PaperCreate.source` so typos
    # can't silently land via the JSON-body route. Kept off the SQL
    # column as a CheckConstraint so v1.5 can add 'zotero' without an
    # ALTER TABLE / migration step.
    # See CRITIQUE-r1.md #1 (Cycle 1): earlier docstring said
    # 'upload' | 'bib' | 'zotero' but the JSON branch + frontend filter
    # wrote/offered 'manual'. Reconciled to match shipped behaviour.
    source: Mapped[str] = mapped_column(String(50))
    # JSON-as-TEXT: original filename, bib raw, zotero key. Kept as
    # JSON column so SQLAlchemy auto-serialises dicts.
    source_metadata: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    file_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Nullable FK with ON DELETE SET NULL — see class docstring on the
    # asymmetric Sessions↔Papers lifecycle.
    source_session_id: Mapped[int | None] = mapped_column(
        ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True
    )
    # Naive UTC. `_utc_now` returns `datetime.now(UTC).replace(tzinfo=None)`
    # to keep the SQLite write/read contract symmetric (the dialect
    # strips TZ at INSERT — see _utc_now docstring + CRITIQUE-r0.md #C1).
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=_utc_now, onupdate=_utc_now
    )

    # Relationships
    chunks: Mapped[list["Chunk"]] = relationship(
        back_populates="paper", cascade="all, delete-orphan"
    )


class Chunk(Base):
    """A retrieval unit (one passage of a paper) with an embedding row in `chunk_embeddings`.

    Existentially tied to its parent `Paper` — `ON DELETE CASCADE`
    removes chunks (and downstream `chunk_embeddings` rows) when the
    Paper is deleted.

    `embedding_status` tracks the synchronous-embed-on-ingest lifecycle
    (per `RAG-DECISIONS.md` §2.2): `'pending'` until embeddings are
    written, `'ready'` after, `'failed'` for the cron-backfill case
    when the embedding API returned an error. R0 only declares the
    column; R1 writes the values.

    `embedding_model_version` records which model produced the embedding
    so v1.5's Voyage swap can re-embed selectively (rows where
    `embedding_model_version != current_model`).
    """
    __tablename__ = "chunks"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    paper_id: Mapped[int] = mapped_column(
        ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    )
    chunk_index: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    page_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # NOT NULL — every chunk records which model embedded it.
    embedding_model_version: Mapped[str] = mapped_column(String(100))
    # 'pending' | 'ready' | 'failed'. Default 'pending' so a row created
    # before the embedding call is in the right state for the
    # cron-backfill path. The CheckConstraint pins this to the documented
    # set at the DB level so typos can't silently land — see
    # CRITIQUE-r0.md finding #10. Adding a new state in v1.5+ requires
    # an explicit DDL migration (intentional friction).
    embedding_status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending"
    )
    # Naive UTC — see Paper.created_at + CRITIQUE-r0.md #C1.
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utc_now)

    __table_args__ = (
        CheckConstraint(
            "embedding_status IN ('pending', 'ready', 'failed')",
            name="ck_chunk_embedding_status",
        ),
    )

    # Relationships
    paper: Mapped["Paper"] = relationship(back_populates="chunks")


class PromptSuggestion(Base):
    """Stores LLM-generated suggestions for prompt improvements."""
    __tablename__ = "prompt_suggestions"

    id: Mapped[int] = mapped_column(primary_key=True)
    prompt_version_id: Mapped[int] = mapped_column(ForeignKey("prompt_versions.id"))
    session_id: Mapped[int] = mapped_column(ForeignKey("sessions.id"))
    suggested_system_prompt: Mapped[str] = mapped_column(Text)
    suggested_user_prompt_template: Mapped[str] = mapped_column(Text)
    reasoning: Mapped[str] = mapped_column(Text)
    rejection_patterns: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(50), default="pending")
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    # Relationships
    prompt_version: Mapped["PromptVersion"] = relationship(back_populates="suggestions")
