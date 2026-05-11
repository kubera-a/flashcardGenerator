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


def _enable_fks(dbapi_conn, _):
    """Mirror of `backend.db.database._enable_sqlite_foreign_keys`.

    Test engines must honour FK ON-DELETE clauses the same way
    production does. See CRITIQUE-r0.md finding #1.
    """
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA foreign_keys = ON")
    cur.close()


def _make_file_engine_with_vec(db_path: Path):
    """Engine bound to a file-backed SQLite with sqlite-vec + FK enforcement."""
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    event.listen(engine, "connect", _load_vec)
    event.listen(engine, "connect", _enable_fks)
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
        # Mirror the cascade trigger from `init_db()` so cascade-delete
        # tests against this helper engine see the same behaviour as
        # production. CRITIQUE-r0.md #C2.
        conn.execute(
            text(
                "CREATE TRIGGER IF NOT EXISTS trg_chunks_delete_embeddings "
                "AFTER DELETE ON chunks "
                "FOR EACH ROW "
                "BEGIN "
                "    DELETE FROM chunk_embeddings WHERE chunk_id = OLD.id; "
                "END"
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


def test_paper_title_is_not_null():
    """Paper.title maps to NOT NULL (per RAG-DECISIONS §3). CRITIQUE-r0.md #9."""
    assert Paper.__table__.c.title.nullable is False


def test_paper_source_is_not_null():
    """Paper.source maps to NOT NULL (per RAG-DECISIONS §3). CRITIQUE-r0.md #9."""
    assert Paper.__table__.c.source.nullable is False


def test_chunk_paper_id_is_not_null():
    """Chunk.paper_id maps to NOT NULL (per RAG-DECISIONS §3). CRITIQUE-r0.md #9."""
    assert Chunk.__table__.c.paper_id.nullable is False


def test_chunk_embedding_status_check_constraint_present():
    """The `ck_chunk_embedding_status` CheckConstraint is declared on Chunk.

    CRITIQUE-r0.md #10 — `embedding_status` is enum-as-text and the
    CheckConstraint policed the documented value set at the DB level.
    """
    constraints = [
        c for c in Chunk.__table__.constraints
        if c.name == "ck_chunk_embedding_status"
    ]
    assert len(constraints) == 1
    sql_text = str(constraints[0].sqltext)
    for v in ("pending", "ready", "failed"):
        assert v in sql_text


def test_chunk_embedding_status_check_rejects_invalid_value(tmp_path):
    """Inserting an invalid embedding_status raises at the DB layer.

    Behavioural complement to `test_chunk_embedding_status_check_constraint_present`
    — proves the constraint is actually enforced, not just declared.
    """
    import pytest as _pytest
    from backend.db.models import Chunk, Paper

    engine = _make_file_engine_with_vec(tmp_path / "ck.db")
    _run_init_db_on(engine)

    SessionLocal = sessionmaker(bind=engine)  # noqa: N806
    db = SessionLocal()
    paper = Paper(title="x", source="upload")
    db.add(paper)
    db.commit()
    db.refresh(paper)

    bad = Chunk(
        paper_id=paper.id,
        chunk_index=0,
        text="x",
        embedding_model_version="m",
        embedding_status="pendnig",  # typo — must be rejected
    )
    db.add(bad)
    with _pytest.raises(Exception, match="(?i)constraint"):
        db.commit()
    db.rollback()
    db.close()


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


def test_chunk_embeddings_rejects_wrong_dim_insert(tmp_path):
    """vec0 raises on an insert whose vector dim doesn't match the column dim."""
    import struct

    import pytest as _pytest

    engine = _make_file_engine_with_vec(tmp_path / "wrongdim.db")
    _run_init_db_on(engine)

    with engine.connect() as conn:
        wrong = [0.0] * 100  # not 1536
        with _pytest.raises(Exception, match="[Dd]imension"):
            conn.execute(
                text(
                    "INSERT INTO chunk_embeddings(chunk_id, embedding) VALUES (:c, :e)"
                ),
                {"c": 1, "e": struct.pack(f"{len(wrong)}f", *wrong)},
            )


# ---------- FK enforcement (CRITIQUE-r0.md #1) ----------


def test_chunk_cascade_actually_fires_on_paper_delete(tmp_path):
    """ON DELETE CASCADE on chunks.paper_id must fire when a paper is deleted.

    This is the behavioural complement to `test_chunk_paper_id_cascades_on_delete`,
    which only inspects metadata. A metadata-only check passes even when
    `PRAGMA foreign_keys = OFF` and SQLite is silently ignoring the clause.
    """
    from backend.db.models import Chunk, Paper

    engine = _make_file_engine_with_vec(tmp_path / "cascade.db")
    _run_init_db_on(engine)

    SessionLocal = sessionmaker(bind=engine)  # noqa: N806
    db = SessionLocal()
    paper = Paper(title="cascade-source", source="upload")
    db.add(paper)
    db.commit()
    db.refresh(paper)
    paper_id = paper.id

    for i in range(3):
        db.add(
            Chunk(
                paper_id=paper_id,
                chunk_index=i,
                text=f"c{i}",
                embedding_model_version="m",
                embedding_status="pending",
            )
        )
    db.commit()
    assert db.query(Chunk).filter(Chunk.paper_id == paper_id).count() == 3

    # Raw-SQL delete bypasses the ORM cascade — the DB-level FK action
    # is what must clean up the chunks. ORM-only cascade is policed by
    # SQLAlchemy `relationship(cascade=...)` and is tested implicitly
    # elsewhere; here we prove the database itself enforces ON DELETE.
    db.execute(text("DELETE FROM papers WHERE id = :id"), {"id": paper_id})
    db.commit()

    assert db.query(Chunk).filter(Chunk.paper_id == paper_id).count() == 0
    db.close()


def test_chunk_embeddings_cleaned_up_on_paper_delete(tmp_path):
    """Deleting a paper cascades to chunks (FK) and chunk_embeddings (trigger).

    The `chunks` FK ON DELETE CASCADE handles the `chunks` rows, but
    `chunk_embeddings` is a vec0 virtual table that doesn't participate
    in SQLite's FK system. The `trg_chunks_delete_embeddings` trigger
    bridges the gap by deleting matching `chunk_embeddings` rows
    AFTER each `chunks` row is deleted (FK cascade or otherwise).

    Without this test the cascade-leak is invisible because chunks does
    clean up but chunk_embeddings doesn't — silently producing ghost
    chunk_ids in KNN results. See CRITIQUE-r0.md #C2.
    """
    import struct

    from backend.db.models import Chunk, Paper

    engine = _make_file_engine_with_vec(tmp_path / "cleanup.db")
    _run_init_db_on(engine)

    SessionLocal = sessionmaker(bind=engine)  # noqa: N806
    db = SessionLocal()
    paper = Paper(title="leakable", source="upload")
    db.add(paper)
    db.commit()
    db.refresh(paper)
    paper_id = paper.id

    chunk = Chunk(
        paper_id=paper_id,
        chunk_index=0,
        text="x",
        embedding_model_version="m",
        embedding_status="pending",
    )
    db.add(chunk)
    db.commit()
    db.refresh(chunk)
    chunk_id = chunk.id

    # Insert the matching embedding row.
    with engine.connect() as conn:
        vec = [0.0] * 1536
        conn.execute(
            text(
                "INSERT INTO chunk_embeddings(chunk_id, embedding) VALUES (:c, :e)"
            ),
            {"c": chunk_id, "e": struct.pack(f"{len(vec)}f", *vec)},
        )
        conn.commit()

    # Sanity: embedding row exists before delete.
    with engine.connect() as conn:
        assert (
            conn.execute(text("SELECT count(*) FROM chunk_embeddings")).scalar()
            == 1
        )

    # Raw delete on papers — FK cascade removes the chunk;
    # trigger removes the embedding row.
    db.execute(text("DELETE FROM papers WHERE id = :id"), {"id": paper_id})
    db.commit()

    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM chunks")).scalar() == 0
        assert (
            conn.execute(text("SELECT count(*) FROM chunk_embeddings")).scalar()
            == 0
        ), "chunk_embeddings row leaked — trigger did not fire"
    db.close()


def test_paper_source_session_id_set_null_on_session_delete(tmp_path):
    """ON DELETE SET NULL on papers.source_session_id must fire when a session
    is deleted — the Paper survives with source_session_id = NULL."""
    from backend.db.models import Paper, Session as DBSession

    engine = _make_file_engine_with_vec(tmp_path / "setnull.db")
    _run_init_db_on(engine)

    SessionLocal = sessionmaker(bind=engine)  # noqa: N806
    db = SessionLocal()
    sess = DBSession(filename="src.pdf", file_path="/src.pdf", llm_provider="openai")
    db.add(sess)
    db.commit()
    db.refresh(sess)
    sess_id = sess.id

    paper = Paper(title="x", source="upload", source_session_id=sess_id)
    db.add(paper)
    db.commit()
    db.refresh(paper)
    paper_id = paper.id

    db.execute(text("DELETE FROM sessions WHERE id = :id"), {"id": sess_id})
    db.commit()

    found = db.query(Paper).filter(Paper.id == paper_id).one()
    assert found.source_session_id is None
    db.close()


# ---------- init_db dim-mismatch guard (CRITIQUE-r0.md #2) ----------


def test_init_db_raises_on_wrong_dim_pre_existing_chunk_embeddings(tmp_path):
    """A pre-existing chunk_embeddings at the wrong dim must surface loudly,
    not silently mask via IF-NOT-EXISTS."""
    import pytest as _pytest

    from backend.db.database import _verify_chunk_embeddings_dim

    engine = _make_file_engine_with_vec(tmp_path / "wrongdim_init.db")
    # Pre-seed the DB with a wrong-dim chunk_embeddings table.
    with engine.connect() as conn:
        conn.execute(
            text(
                "CREATE VIRTUAL TABLE chunk_embeddings USING vec0("
                "chunk_id INTEGER PRIMARY KEY, embedding float[1024])"
            )
        )
        conn.commit()

    with engine.connect() as conn, _pytest.raises(RuntimeError, match="dim=1024"):
        _verify_chunk_embeddings_dim(conn, expected_dim=1536)


def test_init_db_dim_guard_passes_on_matching_dim(tmp_path):
    """Sanity: the dim guard is a no-op when an existing table matches the configured dim."""
    from backend.db.database import _verify_chunk_embeddings_dim

    engine = _make_file_engine_with_vec(tmp_path / "matchdim.db")
    with engine.connect() as conn:
        conn.execute(
            text(
                "CREATE VIRTUAL TABLE chunk_embeddings USING vec0("
                "chunk_id INTEGER PRIMARY KEY, embedding float[1536])"
            )
        )
        conn.commit()

    with engine.connect() as conn:
        # No raise.
        _verify_chunk_embeddings_dim(conn, expected_dim=1536)


def test_init_db_dim_guard_no_op_on_fresh_db(tmp_path):
    """When chunk_embeddings doesn't exist yet, the guard returns silently."""
    from backend.db.database import _verify_chunk_embeddings_dim

    engine = _make_file_engine_with_vec(tmp_path / "fresh_init.db")
    with engine.connect() as conn:
        # No raise — table doesn't exist.
        _verify_chunk_embeddings_dim(conn, expected_dim=1536)


def test_init_db_dim_guard_accepts_bit_column_type(tmp_path):
    """The guard recognises bit[N] in addition to float[N] (R4 forward-compat).

    R4 may introduce a `bit[N]` quantised companion table. The Cycle 1
    regex `r"float\\[(\\d+)\\]"` would have rejected this as "not vec0".
    Cycle 2's broader regex `(?:float|bit|int8)[N]` accepts it.
    See CRITIQUE-r0.md #C5.
    """
    from backend.db.database import _verify_chunk_embeddings_dim

    engine = _make_file_engine_with_vec(tmp_path / "bit.db")
    with engine.connect() as conn:
        conn.execute(
            text(
                "CREATE VIRTUAL TABLE chunk_embeddings USING vec0("
                "chunk_id INTEGER PRIMARY KEY, embedding bit[1536])"
            )
        )
        conn.commit()
    with engine.connect() as conn:
        # No raise — bit[1536] at the expected dim passes the guard.
        _verify_chunk_embeddings_dim(conn, expected_dim=1536)


# ---------- timestamp round-trip (CRITIQUE-r0.md #C1) ----------


def test_paper_created_at_roundtrips_consistently(tmp_path):
    """Paper.created_at writes and reads back as a naive datetime — no aware/naive split.

    SQLite's DATETIME doesn't preserve TZ info, and SQLAlchemy's
    dialect strips it at INSERT. Cycle 1's #7 fix used
    DateTime(timezone=True) + datetime.now(UTC) (aware) which produced
    an asymmetric contract (write aware, read naive) and threw
    TypeError on cross-comparison. Cycle 2's #C1 fix makes _utc_now
    return a naive value so the round-trip is symmetric.
    """
    from datetime import UTC, datetime

    from backend.db.models import Paper

    engine = _make_file_engine_with_vec(tmp_path / "tz.db")
    _run_init_db_on(engine)
    SessionLocal = sessionmaker(bind=engine)  # noqa: N806
    db = SessionLocal()
    paper = Paper(title="x", source="upload")
    db.add(paper)
    db.commit()
    db.refresh(paper)

    # SQLite reality: stored value is naive UTC.
    assert paper.created_at.tzinfo is None
    # And it's comparable to another _utc_now() without aware/naive errors.
    diff = (datetime.now(UTC).replace(tzinfo=None) - paper.created_at).total_seconds()
    assert 0 <= diff < 60  # generous window for test flakiness
    db.close()


# ---------- R4: USE_BIT_QUANTIZATION plumbing ----------


def test_init_db_creates_bit_table_when_flag_on(monkeypatch, tmp_path):
    """When USE_BIT_QUANTIZATION=true, init_db creates `chunk_embeddings_bit`
    + the cascade trigger. When false, the bit table is absent.

    Tests against a file-backed engine so the production `init_db()`
    path (bound to the prod engine) doesn't pollute test state. We
    monkeypatch the prod engine's URL to a per-test file and call
    `init_db()` directly.
    """
    import importlib

    # Point the prod engine at a per-test file.
    db_path = tmp_path / "bitq_on.db"
    monkeypatch.setenv("USE_BIT_QUANTIZATION", "true")
    monkeypatch.setenv("FLASHCARD_DATA_DIR", str(tmp_path))

    # Reload settings + database modules so the env var is picked up.
    from config import settings as _settings_mod
    importlib.reload(_settings_mod)
    from backend.db import database as _db_mod
    importlib.reload(_db_mod)

    _db_mod.init_db()

    inspector = inspect(_db_mod.engine)
    table_names = set(inspector.get_table_names())
    # The bit table is a virtual table; SQLAlchemy's inspector includes
    # vec0 virtual tables in get_table_names() on recent SQLAlchemy.
    # Defensive: query sqlite_master directly for the test.
    with _db_mod.engine.connect() as conn:
        names = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='table' AND name IN "
                    "('chunk_embeddings','chunk_embeddings_bit')"
                )
            ).fetchall()
        }
    _db_mod.engine.dispose()

    assert "chunk_embeddings" in names
    assert "chunk_embeddings_bit" in names, (
        f"bit companion table missing when flag is on; saw {names}"
    )

    # Reset the env + module state so subsequent tests see the default.
    monkeypatch.delenv("USE_BIT_QUANTIZATION", raising=False)
    importlib.reload(_settings_mod)
    importlib.reload(_db_mod)


def test_init_db_skips_bit_table_when_flag_off(monkeypatch, tmp_path):
    """Default-off path: bit table is absent (zero storage cost)."""
    import importlib

    monkeypatch.setenv("FLASHCARD_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("USE_BIT_QUANTIZATION", raising=False)

    from config import settings as _settings_mod
    importlib.reload(_settings_mod)
    from backend.db import database as _db_mod
    importlib.reload(_db_mod)

    _db_mod.init_db()

    with _db_mod.engine.connect() as conn:
        names = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='table' AND name IN "
                    "('chunk_embeddings','chunk_embeddings_bit')"
                )
            ).fetchall()
        }
    _db_mod.engine.dispose()

    assert "chunk_embeddings" in names
    assert "chunk_embeddings_bit" not in names, (
        f"bit table created with flag off; storage waste — saw {names}"
    )

    # Reset module state for downstream tests.
    importlib.reload(_settings_mod)
    importlib.reload(_db_mod)


def test_chunk_embeddings_bit_ddl_includes_bit_column_type():
    """Sanity: the DDL helper produces a `bit[N]` column type."""
    from backend.db.database import _chunk_embeddings_bit_ddl

    ddl = _chunk_embeddings_bit_ddl(1536)
    assert "chunk_embeddings_bit" in ddl
    assert "bit[1536]" in ddl
    assert "IF NOT EXISTS" in ddl  # idempotent


def test_init_db_warns_and_sets_gap_flag_when_bit_table_under_populated(
    monkeypatch, tmp_path
):
    """CRITIQUE-r4-cycle2 #1 — when the flag is on and the bit table is
    under-populated vs the float table, `init_db()` must:

      (a) emit a WARNING log so operators see the populate gap before
          the first query returns silently empty;
      (b) set `BIT_POPULATE_GAP_DETECTED=True` so `rag_service.retrieve`
          can fast-path to the float32 SQL and skip the wasted bit
          round-trip.

    Cycle 1 added the warning code but the captured-at-import flag
    broke testability; Cycle 2 fixes both.

    Note on logging: we patch `_db_mod.logger.warning` directly rather
    than relying on pytest's caplog. The latter is flaky across the
    reload boundary because the logger object the reloaded module
    refers to may not be the same instance pytest is capturing.
    """
    import importlib
    import struct

    monkeypatch.setenv("FLASHCARD_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("USE_BIT_QUANTIZATION", raising=False)

    from config import settings as _settings_mod
    importlib.reload(_settings_mod)
    from backend.db import database as _db_mod
    importlib.reload(_db_mod)

    # Phase 1: flag off — init_db on a fresh DB. Populate the float
    # table with a chunk so the "existing corpus" precondition holds.
    _db_mod.init_db()
    assert _db_mod.BIT_POPULATE_GAP_DETECTED is False

    # Seed the float table with one chunk (mimics "ingested before flag").
    from backend.db.models import Chunk, Paper
    from sqlalchemy.orm import sessionmaker
    SessionLocal = sessionmaker(bind=_db_mod.engine)  # noqa: N806
    db = SessionLocal()
    paper = Paper(title="pre-existing", source="upload")
    db.add(paper)
    db.commit()
    db.refresh(paper)
    chunk = Chunk(
        paper_id=paper.id,
        chunk_index=0,
        text="x",
        embedding_model_version="m",
        embedding_status="ready",
    )
    db.add(chunk)
    db.commit()
    db.refresh(chunk)
    vec = [0.0] * 1536
    db.execute(
        text(
            "INSERT INTO chunk_embeddings(chunk_id, embedding) "
            "VALUES (:c, :e)"
        ),
        {"c": chunk.id, "e": struct.pack(f"{len(vec)}f", *vec)},
    )
    db.commit()
    db.close()

    # Phase 2: flip the flag and re-run init_db. The bit table is
    # created empty; the gap is detected.
    monkeypatch.setenv("USE_BIT_QUANTIZATION", "true")
    importlib.reload(_settings_mod)
    # Don't reload _db_mod — its `_settings` alias already points at
    # the reloaded settings module. Verify the symmetry:
    # `database._settings.USE_BIT_QUANTIZATION` now reflects the env var.
    assert _db_mod._settings.USE_BIT_QUANTIZATION is True

    # Spy on the logger directly — caplog is unreliable across the
    # reload + multi-engine boundary in this test.
    captured: list[str] = []
    original_warning = _db_mod.logger.warning

    def _capture(msg, *args, **kwargs):
        try:
            captured.append(msg % args if args else msg)
        except Exception:
            captured.append(str(msg))
        return original_warning(msg, *args, **kwargs)

    monkeypatch.setattr(_db_mod.logger, "warning", _capture)

    _db_mod.init_db()

    # (a) warning fired.
    assert any("under-populated" in m for m in captured), (
        f"expected under-populated warning; got: {captured}"
    )
    # (b) gap flag set.
    assert _db_mod.BIT_POPULATE_GAP_DETECTED is True

    _db_mod.engine.dispose()

    # Cleanup so downstream tests see the default state.
    monkeypatch.delenv("USE_BIT_QUANTIZATION", raising=False)
    importlib.reload(_settings_mod)
    importlib.reload(_db_mod)
