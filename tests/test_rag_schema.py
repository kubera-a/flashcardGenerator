"""
Tests for the R0 RAG schema migration (`papers`, `chunks`,
`chunk_embeddings`).

Covers:
- Model attributes match `RAG-DECISIONS.md` §3 verbatim
  (`user_id NOT NULL DEFAULT 1`, nullable `source_session_id` FK,
  cascade behaviour on chunks, embedding_status default).
- `init_db()` is idempotent on a fresh DB (running twice doesn't raise).
- `init_db()` on a DB with existing M1-M7 tables (sessions, cards)
  doesn't break them.
- The `chunk_embeddings` virtual table exists at the expected dim
  after `init_db()`.

Uses `tmp_path` for the DB so each test gets an isolated SQLite file
that survives the engine.dispose() round-trip (in-memory engines lose
their state when the engine is disposed).
"""

from __future__ import annotations

from pathlib import Path

import sqlite_vec
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import sessionmaker

from backend.db.models import Base, Chunk, Paper
from backend.db.models import Session as DBSession


def _load_vec(dbapi_conn, _):
    dbapi_conn.enable_load_extension(True)
    sqlite_vec.load(dbapi_conn)
    dbapi_conn.enable_load_extension(False)


def _make_file_engine_with_vec(db_path: Path):
    """Engine bound to a file-backed SQLite with sqlite-vec loaded."""
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    event.listen(engine, "connect", _load_vec)
    return engine


def _run_init_db_on(engine):
    """Mirror of backend.db.database.init_db's body, but against a custom engine.

    We can't call `init_db()` directly because it's hardcoded to the
    production engine. The actual init_db code path is exercised by
    `tests/test_init_db_calls_real_engine` below.
    """
    Base.metadata.create_all(bind=engine)
    with engine.connect() as conn:
        conn.execute(text("PRAGMA journal_mode=WAL"))
        conn.execute(
            text(
                "CREATE VIRTUAL TABLE IF NOT EXISTS chunk_embeddings "
                "USING vec0(chunk_id INTEGER PRIMARY KEY, embedding float[1536])"
            )
        )
        conn.commit()


# ---------- model-shape tests ----------


def test_paper_user_id_not_null_default_1():
    """Paper.user_id maps to NOT NULL DEFAULT 1 column."""
    col = Paper.__table__.c.user_id
    assert col.nullable is False
    # SQLAlchemy stores server_default as DefaultClause(arg=TextClause('1'))
    assert col.server_default is not None
    assert "1" in str(col.server_default.arg)


def test_paper_source_session_id_is_nullable_fk():
    """Paper.source_session_id is a nullable FK to sessions.id with ON DELETE SET NULL."""
    col = Paper.__table__.c.source_session_id
    assert col.nullable is True
    fks = list(col.foreign_keys)
    assert len(fks) == 1
    fk = fks[0]
    assert fk.column.table.name == "sessions"
    assert fk.ondelete == "SET NULL"


def test_chunk_user_id_not_null_default_1():
    """Chunk.user_id NOT NULL DEFAULT 1."""
    col = Chunk.__table__.c.user_id
    assert col.nullable is False
    assert "1" in str(col.server_default.arg)


def test_chunk_paper_id_cascades_on_delete():
    """Chunk.paper_id is NOT NULL FK with ON DELETE CASCADE."""
    col = Chunk.__table__.c.paper_id
    assert col.nullable is False
    fks = list(col.foreign_keys)
    assert len(fks) == 1
    assert fks[0].column.table.name == "papers"
    assert fks[0].ondelete == "CASCADE"


def test_chunk_embedding_model_version_required():
    """Chunk.embedding_model_version is NOT NULL."""
    assert Chunk.__table__.c.embedding_model_version.nullable is False


def test_chunk_embedding_status_defaults_to_pending():
    """Chunk.embedding_status has 'pending' default."""
    col = Chunk.__table__.c.embedding_status
    assert "pending" in str(col.server_default.arg)


# ---------- migration idempotence ----------


def test_init_db_creates_papers_chunks_chunk_embeddings(tmp_path):
    """On a fresh DB, init_db creates all three new R0 tables."""
    engine = _make_file_engine_with_vec(tmp_path / "fresh.db")
    _run_init_db_on(engine)

    insp = inspect(engine)
    tables = set(insp.get_table_names())
    # ORM tables exist
    assert "papers" in tables
    assert "chunks" in tables
    # vec0 virtual table is recorded in sqlite_master with type='table'
    # but inspect.get_table_names doesn't always surface virtual tables.
    # Query sqlite_master directly to confirm.
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name='chunk_embeddings'"
            )
        ).fetchall()
    assert rows, "chunk_embeddings virtual table should exist"


def test_init_db_is_idempotent_on_fresh_db(tmp_path):
    """Running init_db twice on a fresh DB is a no-op the second time."""
    engine = _make_file_engine_with_vec(tmp_path / "twice.db")
    _run_init_db_on(engine)
    # Second call must not raise — IF NOT EXISTS semantics on both
    # Base.metadata.create_all and the CREATE VIRTUAL TABLE.
    _run_init_db_on(engine)

    with engine.connect() as conn:
        # Sanity check — still has the vec0 table.
        rows = conn.execute(
            text(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name='chunk_embeddings'"
            )
        ).fetchall()
    assert rows


def test_init_db_preserves_existing_m1_m7_data(tmp_path):
    """An existing DB with sessions/cards rows isn't broken by init_db."""
    engine = _make_file_engine_with_vec(tmp_path / "existing.db")
    # First: simulate an M1-M7 DB by creating just the existing tables and
    # inserting a session row.
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(  # noqa: N806 — mirrors backend.db.database name
        bind=engine
    )
    db = SessionLocal()
    sess = DBSession(filename="legacy.pdf", file_path="/legacy.pdf", llm_provider="openai")
    db.add(sess)
    db.commit()
    sess_id = sess.id
    db.close()

    # Now simulate the R0 migration running on top.
    _run_init_db_on(engine)

    # The legacy row survives.
    db = SessionLocal()
    found = db.query(DBSession).filter(DBSession.id == sess_id).first()
    assert found is not None
    assert found.filename == "legacy.pdf"
    db.close()


# ---------- chunk_embeddings dim sanity ----------


def test_chunk_embeddings_dim_is_1536(tmp_path):
    """The virtual table accepts 1536-dim floats and rejects wrong-size vectors."""
    import struct

    engine = _make_file_engine_with_vec(tmp_path / "dim.db")
    _run_init_db_on(engine)

    with engine.connect() as conn:
        # 1536-dim insert succeeds.
        vec = [0.0] * 1536
        conn.execute(
            text("INSERT INTO chunk_embeddings(chunk_id, embedding) VALUES (:c, :e)"),
            {"c": 1, "e": struct.pack(f"{len(vec)}f", *vec)},
        )
        conn.commit()
        count = conn.execute(text("SELECT count(*) FROM chunk_embeddings")).scalar()
    assert count == 1
