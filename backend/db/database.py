"""Database configuration and session management."""

import logging
import re
from collections.abc import Generator

import sqlite_vec
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from config import settings as _settings
from config.settings import DATA_DIR, EMBEDDING_CONFIG

# CRITIQUE-r4-cycle2 #1 — `USE_BIT_QUANTIZATION` is intentionally NOT
# bound here as a module-level name. Cycle 1 captured it at import-time,
# so tests that monkeypatch `config.settings.USE_BIT_QUANTIZATION` had
# no effect on `init_db()`'s read of the flag — asymmetric with
# `rag_service._use_bit_quantization()` which lives-reads from the
# settings module. Use `_settings.USE_BIT_QUANTIZATION` everywhere
# below so the symmetry is preserved.

logger = logging.getLogger(__name__)

# Database path
DATABASE_URL = f"sqlite:///{DATA_DIR / 'flashcards.db'}"


def _load_sqlite_vec_extension(dbapi_conn, _connection_record) -> None:
    """SQLAlchemy `connect` listener — load `sqlite-vec` on every new connection.

    Why a connect-listener and not an `init_db`-level one-shot:

    SQLite extensions are loaded **per connection**, not per database. SQLAlchemy's
    `QueuePool` keeps a pool of connections and reuses them; new connections can be
    created at any time as the pool grows. Running `SELECT load_extension(...)` once
    at `init_db()` only loads the extension on whichever connection happened to be
    checked out — every subsequent fresh connection from the pool would not have
    it. The connect-listener fires on every new physical connection, which is the
    only correct place for this.

    `sqlite_vec.loadable_path()` resolves the platform-specific extension binary
    (the `sqlite-vec` Python package ships pre-built artifacts for Linux/macOS/
    Windows). We toggle `enable_load_extension(False)` after loading to revert to
    the default-secure posture — only the connect listener needs the privilege.
    """
    dbapi_conn.enable_load_extension(True)
    sqlite_vec.load(dbapi_conn)
    dbapi_conn.enable_load_extension(False)


def _enable_sqlite_foreign_keys(dbapi_conn, _connection_record) -> None:
    """SQLAlchemy `connect` listener — enable FK enforcement per connection.

    SQLite ships with ``PRAGMA foreign_keys = OFF`` by default. Without
    this listener, the ``ON DELETE CASCADE`` clause on ``Chunk.paper_id``
    and the ``ON DELETE SET NULL`` clause on ``Paper.source_session_id``
    are emitted in DDL but never honoured at runtime — deletes silently
    leave orphan rows in ``chunks`` and dangling-FK rows in ``papers``.

    The pragma is per-connection (not per-database), so it must be set
    on every new physical connection. Same reasoning as the
    ``sqlite-vec`` extension load above.

    See CRITIQUE-r0.md finding #1.
    """
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA foreign_keys = ON")
    cur.close()


# Create engine
engine = create_engine(
    DATABASE_URL,
    connect_args={
        "check_same_thread": False,  # Needed for SQLite
        "timeout": 30,  # Wait up to 30s for locks instead of failing immediately
    },
    echo=False,
)

# Attach the sqlite-vec extension loader to every new connection on this engine.
# Must be attached *after* the engine is created (the event API takes an engine
# or a class — we use the engine instance so test-time engines created via
# `create_engine` separately do not pick this up).
event.listen(engine, "connect", _load_sqlite_vec_extension)
# FK enforcement listener — emit `PRAGMA foreign_keys = ON` on every new
# connection so the schema's `ON DELETE CASCADE` / `SET NULL` clauses
# actually fire. See `_enable_sqlite_foreign_keys` docstring + CRITIQUE-r0.md #1.
event.listen(engine, "connect", _enable_sqlite_foreign_keys)

# Session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db() -> Generator[Session, None, None]:
    """Dependency that provides a database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# CRITIQUE-r4-cycle2 #2 — populate-gap state, computed once at init_db
# time. Read by `rag_service` to decide whether the runtime fallback
# from the bit path to the float32 path is needed.
#
# When the bit table is fully populated (or the flag is off), this is
# False — bit queries take the single-round-trip happy path. When the
# flag is on but the bit table is under-populated (the documented
# populate gap), this is True — `rag_service` short-circuits to the
# float32 path immediately rather than paying for two round-trips on
# every query.
BIT_POPULATE_GAP_DETECTED: bool = False


def run_migrations() -> None:
    """Run database migrations for schema updates."""
    with engine.connect() as conn:
        # Check if sessions table exists first
        result = conn.execute(
            text(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='sessions'"
            )
        )
        if result.fetchone():
            # Check if source_type column exists in sessions table
            result = conn.execute(text("PRAGMA table_info(sessions)"))
            columns = [row[1] for row in result.fetchall()]

            if "source_type" not in columns:
                logger.info("Adding source_type column to sessions table")
                conn.execute(
                    text(
                        "ALTER TABLE sessions ADD COLUMN source_type VARCHAR(50) DEFAULT 'pdf'"
                    )
                )
                conn.commit()
                logger.info("Migration complete: source_type column added")

            if "display_name" not in columns:
                logger.info("Adding display_name column to sessions table")
                conn.execute(
                    text("ALTER TABLE sessions ADD COLUMN display_name VARCHAR(255)")
                )
                conn.commit()
                logger.info("Migration complete: display_name column added")

        # Check if card_images table exists
        result = conn.execute(
            text(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='card_images'"
            )
        )
        if not result.fetchone():
            logger.info("Creating card_images table")
            conn.execute(
                text("""
                CREATE TABLE card_images (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    card_id INTEGER NOT NULL,
                    session_id INTEGER NOT NULL,
                    original_filename VARCHAR(500) NOT NULL,
                    stored_filename VARCHAR(500) NOT NULL,
                    media_type VARCHAR(100) DEFAULT 'image/png',
                    file_size INTEGER DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (card_id) REFERENCES cards(id) ON DELETE CASCADE,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                )
            """)
            )
            conn.commit()
            logger.info("Migration complete: card_images table created")


# RAG v1 schema — chunk_embeddings is a sqlite-vec virtual table (vec0
# module) and cannot be declared via SQLAlchemy's Declarative mapper.
# Created idempotently in `init_db()` after the ORM tables exist.
#
# Dimension is sourced from `EMBEDDING_CONFIG["openai"]["dimensions"]`
# (1536 for `text-embedding-3-small`) so swaps to a different dim model
# (Voyage at 1024 dims in v1.5) are a config-only change rather than a
# code change.
#
# **vec0 MATCH-only constraint** — virtual tables created with the vec0
# module only support `WHERE embedding MATCH ? AND k = ? ORDER BY distance`.
# They do NOT support compound predicates like
# `WHERE embedding MATCH ? AND chunk_id IN (...)` or
# `WHERE embedding MATCH ? AND embedding_status = 'ready'`. Filtering
# by ORM-column predicates must happen POST-MATCH via a JOIN to the
# `chunks` table. See sqlite-vec KNN docs:
# https://alexgarcia.xyz/sqlite-vec/features/knn.html
# (CRITIQUE-r0.md finding #12).


def _chunk_embeddings_ddl(dim: int) -> str:
    """Return the `CREATE VIRTUAL TABLE IF NOT EXISTS chunk_embeddings ...` DDL."""
    return (
        "CREATE VIRTUAL TABLE IF NOT EXISTS chunk_embeddings USING vec0("
        f"chunk_id INTEGER PRIMARY KEY, embedding float[{dim}])"
    )


def _chunk_embeddings_bit_ddl(dim: int) -> str:
    """Return the bit-quantized companion table DDL.

    Created iff ``USE_BIT_QUANTIZATION=true`` (RAG-DECISIONS §2.2). The
    bit column stores 1 bit/dim (192 B/vector at 1536 dims) vs. 6144 B
    for the float32 source-of-truth. Populated separately — R4 only
    ships the DDL + the rescore query path; the bulk-quantize backfill
    is a v1.5 operational chore.
    """
    return (
        "CREATE VIRTUAL TABLE IF NOT EXISTS chunk_embeddings_bit USING vec0("
        f"chunk_id INTEGER PRIMARY KEY, embedding bit[{dim}])"
    )


# Companion trigger that mirrors the float32 cascade-cleanup to the bit
# table. Idempotent. Only installed when `USE_BIT_QUANTIZATION=true`;
# when off the bit table doesn't exist so the trigger has nothing to
# fire on.
_CHUNK_EMBEDDINGS_BIT_DELETE_TRIGGER = (
    "CREATE TRIGGER IF NOT EXISTS trg_chunks_delete_embeddings_bit "
    "AFTER DELETE ON chunks "
    "FOR EACH ROW "
    "BEGIN "
    "    DELETE FROM chunk_embeddings_bit WHERE chunk_id = OLD.id; "
    "END"
)


# Module-level alias preserved for backwards compatibility with any external
# callers that referenced the constant directly. The hard-coded 1536 here
# matches the production default; the actual DDL used in `init_db()` is
# generated dynamically from `EMBEDDING_CONFIG`.
_CHUNK_EMBEDDINGS_DDL = _chunk_embeddings_ddl(1536)


# `chunks` FK cascade reaches `chunks` itself but cannot reach the
# `chunk_embeddings` vec0 virtual table — virtual tables don't participate
# in SQLite's FK system. Without this trigger, `chunk_embeddings` rows
# leak whenever their parent `chunks` row is cascade-deleted (e.g. via
# `DELETE FROM papers` once R1 ships the delete endpoint). Leaked rows
# still match KNN queries, returning ghost chunk_ids with no row in
# `chunks` — a silent recall-and-correctness bug.
#
# `AFTER DELETE ... FOR EACH ROW` fires once per chunk removed,
# including the rows removed by FK cascade. `IF NOT EXISTS` keeps
# `init_db()` idempotent. See CRITIQUE-r0.md finding #C2 (Cycle 2).
_CHUNK_EMBEDDINGS_DELETE_TRIGGER = (
    "CREATE TRIGGER IF NOT EXISTS trg_chunks_delete_embeddings "
    "AFTER DELETE ON chunks "
    "FOR EACH ROW "
    "BEGIN "
    "    DELETE FROM chunk_embeddings WHERE chunk_id = OLD.id; "
    "END"
)


def _verify_chunk_embeddings_dim(conn, expected_dim: int) -> None:
    """Guard against re-running `init_db()` when an existing `chunk_embeddings`
    virtual table was created at a different dimension.

    `CREATE VIRTUAL TABLE IF NOT EXISTS` is silent if the table already
    exists — even if its DDL embeds a different dim. That silently leaves
    the wrong-dim table in place, and subsequent inserts at the configured
    dim fail at runtime with a cryptic `Dimension mismatch` error.

    This helper reads the existing table's DDL from `sqlite_master`,
    extracts the dim, and raises a loud `RuntimeError` if it doesn't
    match `expected_dim`. A real dim change requires an explicit
    migration step (drop the virtual table, recreate at the new dim,
    re-populate from a re-embed pass) — out of scope for R0 but the
    guard surfaces the situation rather than silently masking it.

    See CRITIQUE-r0.md finding #2.
    """
    row = conn.execute(
        text(
            "SELECT sql FROM sqlite_master "
            "WHERE name='chunk_embeddings' AND type='table'"
        )
    ).first()
    if row is None:
        # Table doesn't exist yet — IF NOT EXISTS will create it at `expected_dim`.
        return
    existing_sql = row[0] or ""
    # Accept any of vec0's supported vector column types: `float[N]`,
    # `bit[N]`, `int8[N]`. Whitespace inside the brackets and case
    # variations are tolerated. R4 may introduce `bit[N]` companion
    # tables; this regex anticipates that without flagging it as a
    # bug. See CRITIQUE-r0.md #C5 (Cycle 2).
    m = re.search(
        r"\b(?:float|bit|int8)\s*\[\s*(\d+)\s*\]", existing_sql, re.IGNORECASE
    )
    if m is None:
        # DDL exists but doesn't expose a recognised vec0 vector shape.
        raise RuntimeError(
            "chunk_embeddings exists but its DDL doesn't expose a recognised "
            "vec0 vector column type (expected `float[N]`, `bit[N]`, or "
            f"`int8[N]`).\n  DDL: {existing_sql!r}"
        )
    actual_dim = int(m.group(1))
    if actual_dim != expected_dim:
        raise RuntimeError(
            f"chunk_embeddings exists with dim={actual_dim} but config "
            f"requests dim={expected_dim}. Migration required: drop the "
            "virtual table, re-create at the new dim, and re-embed.\n"
            f"  DDL: {existing_sql!r}\n"
            "  See RAG-DECISIONS §3 and CRITIQUE-r0.md finding #2."
        )


def init_db() -> None:
    """Initialize the database by creating all tables.

    Idempotent: running on a fresh DB creates everything; running on a
    DB with existing M1-M7 tables (sessions, cards, prompt_versions, ...)
    leaves them alone and creates only what's missing. Same posture as
    `run_migrations()` — `CREATE TABLE IF NOT EXISTS` semantics.

    Raises:
        RuntimeError: if a pre-existing `chunk_embeddings` virtual table
            has a different dim than the currently-configured
            `EMBEDDING_CONFIG["openai"]["dimensions"]`. See
            `_verify_chunk_embeddings_dim`.
    """
    from backend.db.models import Base

    Base.metadata.create_all(bind=engine)

    expected_dim = EMBEDDING_CONFIG["openai"]["dimensions"]

    # Enable WAL mode for concurrent read/write access
    with engine.connect() as conn:
        conn.execute(text("PRAGMA journal_mode=WAL"))
        # Verify any pre-existing chunk_embeddings table matches the
        # configured dim before the IF-NOT-EXISTS no-op silently masks
        # a mismatch (CRITIQUE-r0.md finding #2).
        _verify_chunk_embeddings_dim(conn, expected_dim)
        # Create the sqlite-vec virtual table for RAG v1. Idempotent
        # via IF NOT EXISTS so re-running init_db() on an existing DB
        # is a no-op for this table (matching the rest of the
        # migration pattern in run_migrations()).
        conn.execute(text(_chunk_embeddings_ddl(expected_dim)))
        # Trigger to clean up `chunk_embeddings` rows when their
        # parent `chunks` row is deleted. FK CASCADE doesn't reach
        # virtual tables, so without this trigger embedding rows
        # would leak on every paper delete. See CRITIQUE-r0.md #C2.
        conn.execute(text(_CHUNK_EMBEDDINGS_DELETE_TRIGGER))
        # Bit-quantization escape hatch (RAG-DECISIONS §2.2, R4).
        # Companion table + cleanup trigger only created when the flag
        # is on — flipping the flag in v1 storage is a deliberate
        # operational decision (the populate-the-bit-table backfill is
        # a separate chore). When the flag is off, the bit table
        # doesn't exist and `chunk_embeddings_bit` references in the
        # retrieval service are unreachable (the `_use_bit_quantization`
        # guard short-circuits before any SQL is issued).
        if _settings.USE_BIT_QUANTIZATION:
            conn.execute(text(_chunk_embeddings_bit_ddl(expected_dim)))
            conn.execute(text(_CHUNK_EMBEDDINGS_BIT_DELETE_TRIGGER))
            # CRITIQUE-r4 #1 — bit-quantization populate gap.
            #
            # `paper_service` only writes to `chunk_embeddings`; the bit
            # companion table is populated by a separate backfill chore
            # (v1.5 — see REVIEW-R4-hardening.md §13 production-deltas).
            # If the flag is flipped on a corpus that was ingested with
            # the flag off, the bit table is empty and
            # `_retrieve_bit_quantized` would silently return zero rows
            # without this signal.
            #
            # Detect the gap at startup and log a LOUD warning so the
            # operator sees it before the first query returns an empty
            # answer. The runtime fallback in `_retrieve_bit_quantized`
            # is the second guard for the per-query path.
            float_count = (
                conn.execute(
                    text("SELECT count(*) FROM chunk_embeddings")
                ).scalar()
                or 0
            )
            bit_count = (
                conn.execute(
                    text("SELECT count(*) FROM chunk_embeddings_bit")
                ).scalar()
                or 0
            )
            # CRITIQUE-r4-cycle2 #2 — set the populate-gap flag at module
            # scope so rag_service can fast-path the runtime fallback
            # without paying for two round-trips per query.
            _gap = float_count > 0 and bit_count < float_count
            if _gap:
                logger.warning(
                    "USE_BIT_QUANTIZATION=true but chunk_embeddings_bit is "
                    "under-populated: %d float rows vs %d bit rows. "
                    "retrieve() will fall back to the float32 path when "
                    "the bit table is empty for the user's chunks. Run "
                    "the v1.5 backfill (scripts/backfill_bit_quantization.py "
                    "— to be added) before relying on this flag in "
                    "production. See REVIEW-R4-hardening.md §13.",
                    float_count,
                    bit_count,
                )
        else:
            # Flag off — gap is N/A (idempotent re-init resets state).
            _gap = False
        # Apply the computed gap state to the module-level flag.
        global BIT_POPULATE_GAP_DETECTED
        BIT_POPULATE_GAP_DETECTED = _gap
        conn.commit()

    # Run migrations for existing databases
    run_migrations()
