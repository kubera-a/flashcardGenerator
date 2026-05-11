"""Paper ingestion + library service.

R1 wires the R0 substrate (Paper/Chunk ORM models, EmbeddingInterface,
chunk_embeddings virtual table) into a public ingestion API.

Architectural contract (locked in `RAG-DECISIONS.md` §2.2):

  - **Reuse, don't reimplement chunking.** PDF text extraction +
    paragraph-aware chunking already exist in `modules/pdf_processor.py`
    (PDFProcessor.segment_content). The integration critique on R0 called
    out re-implementing this as the #1 risk; this module *only* calls
    into it.
  - **Synchronous embed-on-ingest with graceful degradation.** Chunks
    land in the DB with `embedding_status='pending'`, then `embed(...)`
    is called in a single batch (OpenAI accepts up to 2048 inputs per
    call — a 100-chunk paper is one HTTP round-trip). On success,
    status → `'ready'` and the `chunk_embeddings` vec0 row is inserted.
    On any exception (rate-limit-exhaustion, network, etc.), status
    stays `'failed'` and the Paper row survives. R1 ships no backfill
    cron; the `'failed'` row is the breadcrumb for v1.5's backfill job.
  - **`.bib` ingest is metadata-only.** No file on disk, no chunks, no
    embeddings. Source flagged as `'bib'` so the Library UI can show a
    distinct badge.
  - **`struct.pack` for vec0 inserts.** sqlite-vec accepts raw
    `float32` byte buffers; no JSON serialization in the hot path.
"""

from __future__ import annotations

import logging
import shutil
import struct
import uuid
from pathlib import Path
from typing import Any

import bibtexparser
from fastapi import HTTPException, UploadFile
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.db.models import Chunk, Paper
from config.settings import EMBEDDING_CONFIG, UPLOADS_DIR
from modules.embedding_interface import EmbeddingInterface
from modules.pdf_processor import PDFProcessor

logger = logging.getLogger(__name__)


# Papers and their PDFs live under a dedicated subdirectory of UPLOADS_DIR
# so the v1 UI can find them without collision with the per-session
# upload paths under UPLOADS_DIR root. Created on first import — same
# pattern as the existing `UPLOADS_DIR.mkdir(...)` in config/settings.py.
_PAPERS_DIR = UPLOADS_DIR / "papers"
_PAPERS_DIR.mkdir(parents=True, exist_ok=True)


def _serialize_vector(vec: list[float]) -> bytes:
    """Pack a 1-D float vector as raw little-endian float32 bytes.

    sqlite-vec accepts this shape directly — no JSON encode, no base64.
    Format string `f"{len(vec)}f"` builds e.g. `"1536f"` for a 1536-dim
    embedding.
    """
    return struct.pack(f"{len(vec)}f", *vec)


def _save_upload_file(file: UploadFile) -> Path:
    """Stream the uploaded file to disk under `_PAPERS_DIR` and return the path.

    Filenames are namespaced with a uuid prefix so re-uploading the same
    title (e.g., `attention.pdf`) doesn't clobber the prior one. The
    original filename is preserved for the user-facing `title` fallback.
    """
    suffix = Path(file.filename or "upload.pdf").suffix or ".pdf"
    stem = Path(file.filename or "upload").stem
    dest = _PAPERS_DIR / f"{stem}-{uuid.uuid4().hex[:8]}{suffix}"
    with dest.open("wb") as out:
        shutil.copyfileobj(file.file, out)
    return dest


def _embed_and_store_chunks(db: Session, chunks: list[Chunk]) -> None:
    """Embed every chunk in one batch, store vectors, flip status.

    Two distinct failure modes, each with right-sized recovery
    (see CRITIQUE-r1-cycle2.md #C2-1):

    1. **Embed-API failure** (network, rate-limit, etc.): no INSERTs
       have fired yet. Just mark all chunks `'failed'` and commit.
       No rollback needed.

    2. **Storage-loop failure** (mid-loop `INSERT INTO chunk_embeddings`
       raising): partial vec0 rows may have been written. Roll back the
       transaction to discard them, re-fetch chunks by PK (the rollback
       expires the ORM objects), and mark them `'failed'`.

    The Paper row survives either way so the user can retry without
    re-uploading. See CRITIQUE-r1.md #3 (Cycle 1) for the initial fix
    that consolidated the two paths into a single try-block; this Cycle 2
    refinement splits them again because the embed-failure path was
    paying for an unnecessary rollback + re-fetch.

    Caller is responsible for the transaction; we `db.commit()` after
    the status flip so partial failures don't leave the DB in an
    inconsistent state.
    """
    if not chunks:
        return

    chunk_ids = [c.id for c in chunks]
    texts_to_embed = [c.text for c in chunks]

    # --- Stage 1: embed API call (no INSERTs yet) ---
    try:
        embed_client = EmbeddingInterface(provider="openai")
        vectors = embed_client.embed(texts_to_embed)
    except Exception as exc:  # noqa: BLE001 — graceful degradation, log + mark failed
        logger.exception(
            "Embedding API failed for %d chunks; marking 'failed'. err=%s",
            len(chunks),
            exc,
        )
        for c in chunks:
            c.embedding_status = "failed"
        db.commit()
        return

    # --- Stage 2: persist vectors + flip status (potential mid-loop failure) ---
    try:
        # sqlite-vec is a virtual table — raw `INSERT INTO
        # chunk_embeddings(...)` via the SQLAlchemy connection; the
        # model isn't ORM-mapped.
        for chunk, vec in zip(chunks, vectors, strict=True):
            db.execute(
                text(
                    "INSERT INTO chunk_embeddings(chunk_id, embedding) "
                    "VALUES (:cid, :e)"
                ),
                {"cid": chunk.id, "e": _serialize_vector(vec)},
            )
            chunk.embedding_status = "ready"
        db.commit()
    except Exception as exc:  # noqa: BLE001 — graceful degradation, log + mark failed
        logger.exception(
            "Storage failed mid-loop for %d chunks; rolling back + marking 'failed'. err=%s",
            len(chunks),
            exc,
        )
        # Roll back partial vec0 inserts + ORM dirty status flips.
        # `db.rollback()` expires the chunk objects in the session;
        # we re-fetch them by primary key to mark them `failed`.
        db.rollback()
        for cid in chunk_ids:
            persisted = db.get(Chunk, cid)
            if persisted is None:
                # See CRITIQUE-r1-cycle2.md #C2-6: chunk vanished
                # between rollback and re-fetch (concurrent delete in
                # v1.5+). Log so an operator audit can recover context.
                logger.warning(
                    "Chunk %d vanished between rollback and re-fetch; ignoring.",
                    cid,
                )
                continue
            persisted.embedding_status = "failed"
        db.commit()


def _embedding_model_version() -> str:
    """Resolve the active embedding model version from `EMBEDDING_CONFIG`.

    Centralized so future Voyage swap (v1.5) is a config-only change.
    """
    return EMBEDDING_CONFIG["openai"]["default_model"]


# ---------- Public API ----------


def create_paper_from_pdf(
    db: Session, file: UploadFile, user_id: int = 1
) -> Paper:
    """Ingest a PDF: save → extract → chunk → embed → store.

    Args:
        db: Active SQLAlchemy session.
        file: The uploaded PDF (FastAPI `UploadFile`).
        user_id: Forward-compat multi-user owner. Defaults to 1 in v1.

    Returns:
        The persisted `Paper` row with its `chunks` collection loaded.

    Raises:
        HTTPException(400): file is empty or extraction produced no text.
    """
    file_path = _save_upload_file(file)
    title = Path(file.filename or file_path.name).stem.replace("_", " ")

    # PDF extraction + chunking — reuse the existing PDFProcessor.
    processor = PDFProcessor()
    raw_text = processor.extract_text_pdfminer(file_path)
    if not raw_text:
        logger.info("pdfminer returned empty text, falling back to pypdf for %s", file_path)
        raw_text = processor.extract_text_pypdf(file_path)

    if not raw_text:
        raise HTTPException(
            status_code=400,
            detail="Could not extract any text from the uploaded PDF.",
        )

    cleaned = processor.clean_text(raw_text)
    chunk_texts = processor.segment_content(cleaned)

    metadata = processor.extract_metadata(file_path)

    paper = Paper(
        user_id=user_id,
        title=metadata.get("title") or title,
        authors=metadata.get("author"),
        year=None,  # PDF metadata doesn't reliably carry year; left for v1.5
        source="upload",
        source_metadata={
            "original_filename": file.filename,
            "page_count": metadata.get("page_count"),
        },
        file_path=str(file_path),
    )
    db.add(paper)
    db.commit()
    db.refresh(paper)

    # Create chunks at status='pending'. Page boundaries aren't tracked
    # by `segment_content` (it's paragraph-bounded, not page-bounded),
    # so page_start/page_end stay NULL — R2's retrieval renders without
    # a page ref if it's None.
    model_version = _embedding_model_version()
    chunks: list[Chunk] = []
    for i, ct in enumerate(chunk_texts):
        chunk = Chunk(
            user_id=user_id,
            paper_id=paper.id,
            chunk_index=i,
            text=ct,
            token_count=len(ct.split()),  # rough word count, not tokenizer-exact
            embedding_model_version=model_version,
            embedding_status="pending",
        )
        db.add(chunk)
        chunks.append(chunk)
    db.commit()
    for c in chunks:
        db.refresh(c)

    _embed_and_store_chunks(db, chunks)
    db.refresh(paper)
    return paper


def create_paper_from_bib(
    db: Session, bib_text: str, user_id: int = 1
) -> tuple[list[Paper], list[str]]:
    """Parse `.bib` text and create one metadata-only Paper per entry.

    `.bib` ingest creates Papers with no `file_path` and no chunks.
    Embeddings are not generated — there's no body text yet (a future
    Zotero PDF-attachment pass would re-route to `create_paper_from_pdf`).

    Args:
        bib_text: Raw `.bib` file content.
        user_id: Forward-compat multi-user owner.

    Returns:
        `(papers, warnings)`. `papers` is the list of successfully
        persisted Paper rows. `warnings` is a list of human-readable
        strings explaining per-entry skips (no title, parse failures).

        Entries without a `title` field are SKIPPED (not coerced to
        `"(untitled)"` like earlier versions did) — see CRITIQUE-r1.md
        #6: silent fallback wrote garbage rows that polluted the library.
        A bib-parse failure on the whole file is also reported via
        `warnings` with an empty `papers` list rather than crashing.
    """
    warnings: list[str] = []
    try:
        # `common_strings=True` mutates a class-level dict on first
        # construction — safe in v1 because we only ever use one parser
        # configuration. The earlier `ignore_nonstandard_types = False`
        # was the implicit default and a no-op; removed per
        # CRITIQUE-r1-cycle2.md #C2-4.
        parser = bibtexparser.bparser.BibTexParser(common_strings=True)
        db_bib = bibtexparser.loads(bib_text, parser=parser)
    except Exception as exc:  # noqa: BLE001 — surface parse errors as warnings
        warnings.append(f"BibTeX parse failed: {exc}")
        return [], warnings

    papers: list[Paper] = []
    for entry in db_bib.entries:
        # Strip outermost braces (BibTeX's "preserve case" markers); a
        # legitimately-blank title falls through to the skip branch.
        title = entry.get("title", "").strip("{}").strip()
        if not title:
            # Defensive: bib IDs are user-supplied. Truncate + use `!r`
            # so any future change to ErrorBanner's rendering (e.g.
            # dangerouslySetInnerHTML) doesn't open an XSS path via
            # crafted bib IDs. React JSX auto-escape covers v1 anyway;
            # this is defense in depth. See CRITIQUE-r1-cycle2.md #C2-9.
            safe_id = (entry.get("ID") or "?")[:64]
            warnings.append(f"Entry {safe_id!r} has no title; skipped")
            continue

        authors = entry.get("author")
        year = None
        if entry.get("year"):
            try:
                year = int(entry["year"])
            except (TypeError, ValueError):
                year = None

        paper = Paper(
            user_id=user_id,
            title=title,
            authors=authors,
            year=year,
            source="bib",
            source_metadata={
                "key": entry.get("ID"),
                "entry_type": entry.get("ENTRYTYPE"),
                "raw_entry": entry,
            },
            file_path=None,
        )
        db.add(paper)
        papers.append(paper)
    db.commit()
    for p in papers:
        db.refresh(p)
    return papers, warnings


def create_paper_from_metadata(
    db: Session, meta: dict[str, Any], user_id: int = 1
) -> Paper:
    """Create a Paper row from a JSON metadata payload — no file, no chunks.

    Used by the `POST /papers/` JSON-body branch. The user supplies
    `{title, authors?, year?, source?, source_metadata?, file_path?}`.
    """
    title = meta.get("title")
    if not title:
        raise HTTPException(status_code=400, detail="title is required")

    paper = Paper(
        user_id=user_id,
        title=title,
        authors=meta.get("authors"),
        year=meta.get("year"),
        source=meta.get("source", "manual"),
        source_metadata=meta.get("source_metadata"),
        file_path=meta.get("file_path"),
    )
    db.add(paper)
    db.commit()
    db.refresh(paper)
    return paper


def list_papers(
    db: Session,
    user_id: int = 1,
    page: int = 1,
    page_size: int = 20,
    search: str | None = None,
    source: str | None = None,
) -> dict[str, Any]:
    """Return a paginated, filtered list of Papers.

    Filters apply at SQL level (not post-hoc): `search` does
    `LIKE %term%` against title, authors, and source_metadata; `source`
    is an exact match against the locked enum
    `'upload'` | `'bib'` | `'manual'` (R1 shipped; 'zotero' is reserved
    for v1.5 but not yet a valid value). See CRITIQUE-r1.md #1.

    Returns:
        `{"items": [Paper, ...], "total": int, "page": int, "page_size": int}`.
    """
    page = max(1, page)
    page_size = max(1, min(page_size, 200))

    q = db.query(Paper).filter(Paper.user_id == user_id)

    if source:
        q = q.filter(Paper.source == source)

    if search:
        pattern = f"%{search}%"
        # Use SQLAlchemy column .ilike() so SQLite's case-insensitive
        # LIKE (ASCII) is used. Production multi-user with non-ASCII
        # search will need an FTS5 index — flagged in production-deltas.
        q = q.filter(
            (Paper.title.ilike(pattern)) | (Paper.authors.ilike(pattern))
        )

    total = q.count()
    items = (
        q.order_by(Paper.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def get_paper(db: Session, paper_id: int, user_id: int = 1) -> Paper:
    """Fetch a Paper by id; raise 404 if not found or owned by other user."""
    paper = (
        db.query(Paper)
        .filter(Paper.id == paper_id, Paper.user_id == user_id)
        .first()
    )
    if paper is None:
        raise HTTPException(status_code=404, detail=f"Paper {paper_id} not found")
    return paper


def delete_paper(db: Session, paper_id: int, user_id: int = 1) -> None:
    """Delete a Paper. Chunks cascade via FK; chunk_embeddings cascade via trigger.

    Both cascade mechanisms are R0 substrate:
      - `chunks.paper_id ... ON DELETE CASCADE` (FK)
      - `trg_chunks_delete_embeddings AFTER DELETE ON chunks` (trigger,
        because vec0 virtual tables don't participate in SQLite FK system)
    """
    paper = get_paper(db, paper_id, user_id)
    db.delete(paper)
    db.commit()
