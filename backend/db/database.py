"""Database configuration and session management."""

import logging
from collections.abc import Generator

import sqlite_vec
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from config.settings import DATA_DIR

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

# Session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db() -> Generator[Session, None, None]:
    """Dependency that provides a database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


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
# Dimension matches `EMBEDDING_CONFIG["openai"]["dimensions"]` (1536 for
# `text-embedding-3-small`). When v1.5 swaps to Voyage at 1024 dims,
# this DDL needs the matching constant — keep the dimension literal in
# sync with `config/settings.py` until a config-driven migration is
# introduced (out of v1 scope per `ROADMAP-RAG.md` line 48).
_CHUNK_EMBEDDINGS_DDL = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS chunk_embeddings USING vec0("
    "chunk_id INTEGER PRIMARY KEY, embedding float[1536])"
)


def init_db() -> None:
    """Initialize the database by creating all tables.

    Idempotent: running on a fresh DB creates everything; running on a
    DB with existing M1-M7 tables (sessions, cards, prompt_versions, ...)
    leaves them alone and creates only what's missing. Same posture as
    `run_migrations()` — `CREATE TABLE IF NOT EXISTS` semantics.
    """
    from backend.db.models import Base

    Base.metadata.create_all(bind=engine)

    # Enable WAL mode for concurrent read/write access
    with engine.connect() as conn:
        conn.execute(text("PRAGMA journal_mode=WAL"))
        # Create the sqlite-vec virtual table for RAG v1. Idempotent
        # via IF NOT EXISTS so re-running init_db() on an existing DB
        # is a no-op for this table (matching the rest of the
        # migration pattern in run_migrations()).
        conn.execute(text(_CHUNK_EMBEDDINGS_DDL))
        conn.commit()

    # Run migrations for existing databases
    run_migrations()
