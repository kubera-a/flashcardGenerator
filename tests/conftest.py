"""
Shared pytest fixtures for the flashcardGenerator backend test suite.

What lives here vs. in individual test files:

  - Anything multiple test files need: DB session, FastAPI client, LLM mocks.
  - Cross-cutting concerns: `no_real_sleep` (autouse, kills `time.sleep`),
    `set_test_api_keys` (autouse, prevents `LLMInterface.__init__` from raising
    `ValueError("API key required")` when constructed in tests).
  - Helpers for building real-but-minimal PDFs (`tmp_pdf`).

What does *not* live here:

  - Domain-specific factories (e.g. "build a session with 3 approved cards").
    Those go in the test file that needs them — easier to read with the test.

Patching philosophy: we patch SDK clients *where they're used* in our code,
not where they're defined upstream. `modules/llm_interface.py` does
`from anthropic import Anthropic`, so by the time tests run, the name
`modules.llm_interface.Anthropic` is its own binding. Patching
`anthropic.Anthropic` would not redirect `modules.llm_interface`'s usage.
See learning-docs/06-pytest-fixtures-sdk-mocking.md ("patch where the name
is used") for the full rationale.
"""

from __future__ import annotations

from collections.abc import Generator
from unittest.mock import MagicMock

import pytest
import sqlite_vec
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

# ---------- Database fixtures ----------


@pytest.fixture(scope="function")
def db_engine():
    """In-memory SQLite engine, fresh per test.

    `Base.metadata.create_all` builds the full schema; `engine.dispose()`
    on teardown drops it. We import the model module here (not at top of
    file) so test collection doesn't fail if the import chain pulls in
    something heavy.

    Why `StaticPool` + `check_same_thread=False`: a `sqlite:///:memory:`
    URL gives each new connection its own private database. When the
    FastAPI `TestClient` runs in a worker thread and creates a fresh
    connection from the pool, that connection sees an empty DB —
    "no such table: sessions" even though the fixture *did* create
    the schema (on a different connection). `StaticPool` pins a single
    connection so every checkout returns the same one, and
    `check_same_thread=False` lets that one connection cross thread
    boundaries.
    """
    from sqlalchemy.pool import StaticPool

    from backend.db.models import Base

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    # Load sqlite-vec so tests that exercise the new RAG schema can use
    # the vec0 virtual table. Mirrors the engine-level listener attached
    # in backend/db/database.py (kept inline here so a future test-only
    # engine swap doesn't silently drop the extension).
    event.listen(engine, "connect", _load_sqlite_vec_on_test_engine)
    # Mirror the production FK-enforcement listener so test engines
    # honour ON DELETE CASCADE / SET NULL the same way production does.
    # See CRITIQUE-r0.md finding #1.
    event.listen(engine, "connect", _enable_sqlite_fks_on_test_engine)
    Base.metadata.create_all(bind=engine)
    # R1 ingestion tests need the `chunk_embeddings` vec0 virtual table
    # + the cascade trigger present (mirrors what `init_db()` does in
    # production). The trigger is what cleans up vec0 rows when a
    # `chunks` row is cascade-deleted via FK — without it, delete-cascade
    # tests pass on the chunks rows but leak chunk_embeddings rows.
    #
    # Import the DDL generators from `backend.db.database` rather than
    # hand-rolling SQL strings here. If `_chunk_embeddings_ddl` evolves
    # (different dim, extra columns) or the trigger definition changes,
    # the test fixture follows automatically. The leading underscore
    # signals "internal to the production module"; the test fixture is
    # an explicit consumer of those internals because it's deliberately
    # mirroring production schema setup. See CRITIQUE-r1.md #5 (Cycle 1).
    from sqlalchemy import text as _text

    from backend.db.database import (
        _CHUNK_EMBEDDINGS_DELETE_TRIGGER,
        _chunk_embeddings_ddl,
    )
    from config.settings import EMBEDDING_CONFIG

    expected_dim = EMBEDDING_CONFIG["openai"]["dimensions"]
    with engine.connect() as conn:
        conn.execute(_text(_chunk_embeddings_ddl(expected_dim)))
        conn.execute(_text(_CHUNK_EMBEDDINGS_DELETE_TRIGGER))
        conn.commit()
    yield engine
    engine.dispose()


def _load_sqlite_vec_on_test_engine(dbapi_conn, _connection_record) -> None:
    """Mirror of `backend.db.database._load_sqlite_vec_extension` for test engines."""
    dbapi_conn.enable_load_extension(True)
    sqlite_vec.load(dbapi_conn)
    dbapi_conn.enable_load_extension(False)


def _enable_sqlite_fks_on_test_engine(dbapi_conn, _connection_record) -> None:
    """Mirror of `backend.db.database._enable_sqlite_foreign_keys` for test engines.

    Test engines created here must honour the schema's ON DELETE clauses
    the same way production does — otherwise cascade/SET-NULL bugs land
    in production unnoticed. See CRITIQUE-r0.md finding #1.
    """
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA foreign_keys = ON")
    cur.close()


# ---------- sqlite-vec engine (session-scoped) ----------


@pytest.fixture(scope="session")
def sqlite_vec_engine():
    """Session-scoped in-memory engine with sqlite-vec extension loaded.

    Used by retrieval-layer tests that don't need the full ORM schema —
    they create their own `vec0` virtual tables and assert on KNN
    results. Session scope avoids paying the extension-load cost on
    every retrieval test.

    Per `RAG-DECISIONS.md` §7, this is one of the three R0 fixture
    extensions (alongside `mock_embedding_response` and
    `mock_anthropic_stream`).
    """
    from sqlalchemy.pool import StaticPool

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    event.listen(engine, "connect", _load_sqlite_vec_on_test_engine)
    event.listen(engine, "connect", _enable_sqlite_fks_on_test_engine)
    yield engine
    engine.dispose()


@pytest.fixture(scope="function")
def db_session(db_engine) -> Generator[Session, None, None]:
    """SQLAlchemy session bound to the per-test in-memory engine."""
    SessionLocal = sessionmaker(  # noqa: N806 — mirrors backend.db.database name
        autocommit=False, autoflush=False, bind=db_engine
    )
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


# ---------- FastAPI test client ----------


@pytest.fixture(scope="function")
def client(db_session) -> Generator[TestClient, None, None]:
    """FastAPI TestClient with `get_db` overridden to yield the per-test session.

    The app is imported lazily so module-collection remains fast even for
    pure-DB or pure-LLM tests that don't need a TestClient.

    `dependency_overrides.clear()` on teardown is non-optional: leaving the
    override in place leaks the test's DB into subsequent tests, producing
    impossible-to-debug cross-test pollution. We wrap the yield in
    try/finally so the cleanup runs even if the test (or `TestClient`'s
    context-exit) raises.
    """
    from backend.db.database import get_db
    from backend.main import app

    def _get_db_override():
        # Cleanup happens in `db_session`'s teardown; this generator
        # just yields the test session for the duration of the request.
        yield db_session

    app.dependency_overrides[get_db] = _get_db_override
    try:
        with TestClient(app) as c:
            yield c
    finally:
        app.dependency_overrides.clear()


# ---------- Test environment defaults ----------


@pytest.fixture(autouse=True)
def set_test_api_keys(monkeypatch):
    """Provide non-empty fake API keys so `LLMInterface.__init__` doesn't raise.

    The class checks `if not OPENAI_API_KEY: raise ValueError(...)` — without
    this fixture, every test that constructs an `LLMInterface` would need to
    set the env var manually. `setattr` on the already-imported `config.settings`
    module is the right hook: `LLMInterface` reads the *attribute*, not the
    env var, at construction time.

    The double-patch (config.settings + modules.llm_interface) is required
    because `llm_interface.py` does `from config.settings import OPENAI_API_KEY`
    at module load, copying the name into its own namespace. Patching only
    one location leaves the other binding stale. The double-patch's
    correctness is verified by `tests/test_conftest_invariants.py` (a
    single dedicated tripwire test), not by per-test assertions — so this
    autouse fixture stays lean for pure-function tests that don't touch
    LLM modules.
    """
    monkeypatch.setattr("config.settings.OPENAI_API_KEY", "test-openai-key")
    monkeypatch.setattr("config.settings.ANTHROPIC_API_KEY", "test-anthropic-key")
    monkeypatch.setattr("modules.llm_interface.OPENAI_API_KEY", "test-openai-key")
    monkeypatch.setattr("modules.llm_interface.ANTHROPIC_API_KEY", "test-anthropic-key")
    # modules.embedding_interface imports OPENAI_API_KEY at module load
    # (same `from config.settings import ...` pattern as llm_interface), so
    # the same double-patch is required. Guarded with `raising=False` so
    # tests that don't import embedding_interface don't fail when the
    # module hasn't been loaded yet.
    monkeypatch.setattr(
        "modules.embedding_interface.OPENAI_API_KEY",
        "test-openai-key",
        raising=False,
    )


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch):
    """Globally short-circuit `time.sleep` so retry-path tests don't actually wait.

    Tenacity's `wait_exponential_jitter` waits up to ~1+2+4+8 = ~15 seconds on
    a 5-attempt failure path. Multiply by every test that exercises the retry
    policy and CI runtimes balloon. `lambda *_: None` ignores any args (the
    function may be called positionally or with keyword args from inside
    tenacity's internals).

    Autouse: every test gets it. If a future test genuinely needs to assert
    on real `time.sleep` behaviour (debouncing, polling, rate-limiter sleeps
    outside the LLM path), restructure the choice when that need arises —
    e.g. capture `time.sleep` in a module-level reference at import time
    before this fixture patches it, and let opt-out tests restore from that
    reference. The shim is preserved as autouse pending a concrete use case
    for opt-in.
    """
    monkeypatch.setattr("time.sleep", lambda *_, **__: None)


# ---------- LLM SDK mocks ----------


@pytest.fixture
def mock_anthropic_client(monkeypatch):
    """Replace `modules.llm_interface.Anthropic` with a MagicMock factory.

    The returned mock is the *client instance*, not the class — useful because
    most assertions are about `client.messages.create.call_count` etc. The mock
    is shaped to satisfy `response.content[0].text` (Anthropic's response form);
    individual tests can override `messages.create.return_value` or
    `messages.create.side_effect` to simulate specific responses or errors.
    """
    fake_client = MagicMock()
    fake_client.messages.create.return_value = MagicMock(
        content=[MagicMock(text='{"cards": [{"front": "Q?", "back": "A."}]}')]
    )
    monkeypatch.setattr(
        "modules.llm_interface.Anthropic", lambda **_kwargs: fake_client
    )
    return fake_client


@pytest.fixture
def mock_openai_client(monkeypatch):
    """Replace `modules.llm_interface.openai.OpenAI` with a MagicMock factory.

    Shaped to satisfy `response.choices[0].message.content` (OpenAI's response
    form). The patch target uses dotted-attribute form because `llm_interface`
    does `import openai` (not `from openai import OpenAI`), so the consumer
    binding lives at `modules.llm_interface.openai.OpenAI`.

    Known limit: this default shape only models the string-completion path
    (`message.content`). Modern OpenAI responses can also carry
    `message.tool_calls` (tool-use) or `message.refusal` (safety) fields.
    Tests that exercise those code paths must construct their own MagicMock
    with the appropriate attributes — mirror the approach in
    `test_call_anthropic_raises_attribute_error_on_non_text_first_block`
    in `tests/test_llm_interface.py`.
    """
    fake_client = MagicMock()
    fake_client.chat.completions.create.return_value = MagicMock(
        choices=[
            MagicMock(
                message=MagicMock(content='{"cards": [{"front": "Q?", "back": "A."}]}')
            )
        ]
    )
    monkeypatch.setattr(
        "modules.llm_interface.openai.OpenAI", lambda **_kwargs: fake_client
    )
    return fake_client


# ---------- Sample data fixtures ----------


@pytest.fixture
def tmp_pdf(tmp_path):
    """Build a real, minimal PDF on disk and return its path.

    Uses `PyPDF2.PdfWriter.add_blank_page` (the same library `pdf_service.py`
    and `pdf_processor.py` already depend on, so no new dep needed). One blank
    Letter-size page is enough for any test that iterates `reader.pages` once;
    tests that need more pages can build their own PDF using the same pattern.
    """
    from PyPDF2 import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    pdf_path = tmp_path / "sample.pdf"
    with pdf_path.open("wb") as f:
        writer.write(f)
    return pdf_path


@pytest.fixture
def patch_session_local(db_session, monkeypatch):
    """Make `SessionLocal()` calls inside service modules return our test session.

    Several services (`prompt_service.seed_initial_prompts`,
    `prompt_evolution_service.analyze_session_and_generate_suggestion`)
    construct their own DB session via `SessionLocal()` because they're
    designed for use in FastAPI background tasks where there's no
    request-bound `Depends(get_db)`. To test them we have to redirect that
    construction at the module level.

    This fixture also disables `db_session.close()` so the function's
    `finally: db.close()` doesn't tear down our test session before the
    test's assertions run. Without that, `db_session.query(...)` after
    the call would raise `InvalidRequestError` on a closed connection.

    Pass the dotted module path of the service whose `SessionLocal`
    binding to redirect, e.g. `patch_session_local("backend.services.prompt_service")`.
    """

    def _patch(module_path: str):
        monkeypatch.setattr(f"{module_path}.SessionLocal", lambda: db_session)
        db_session.close = lambda: None  # type: ignore[method-assign]

    return _patch


@pytest.fixture
def seed_active_prompt(db_session):
    """Insert a single active GENERATION prompt row so services depending
    on an active generation prompt have something to find.

    Returns the inserted PromptVersion so tests can reference its id.

    Contract: the fixture inserts exactly one `is_active=True` row of type
    GENERATION. Tests that need additional active prompts of the same type
    (or a multi-version-then-deactivate scenario) should NOT layer more
    `is_active=True` rows on top of this fixture's row — production likely
    enforces a "one active per type" invariant, and the service helpers
    (`get_active_prompt`) return only the FIRST match. To test multi-version
    flows, deactivate this fixture's row first or set up the rows manually
    without using this fixture.
    """
    from backend.db.models import PromptType, PromptVersion

    pv = PromptVersion(
        prompt_type=PromptType.GENERATION.value,
        system_prompt="You are a test prompt.",
        user_prompt_template="Generate cards for: {content}",
        version=1,
        is_active=True,
    )
    db_session.add(pv)
    db_session.commit()
    db_session.refresh(pv)
    return pv


# ---------- Factory fixtures for DB rows ----------
#
# These promote the `_make_session` / `_make_card` helpers that previously
# lived in five separate test files (each with subtly different defaults).
# Centralising them here means a schema change to `Session` or `Card`
# touches one place, not five — and ensures the test suite uses one
# consistent set of defaults across files.
#
# Tests pass keyword overrides to customise specific fields:
#
#   s = make_session(filename="alpha.pdf", llm_provider="anthropic")
#   c = make_card(s.id, status=CardStatus.APPROVED.value)


@pytest.fixture
def make_session(db_session):
    """Factory: insert a `Session` row with overridable defaults.

    Defaults match the most common test shape: an OpenAI session whose
    file lives at `/tmp/test.pdf`. Tests override anything they care
    about (filename, llm_provider, status, prompt_version_id, etc.).
    """
    from backend.db.models import Session as DBSession

    def _make(**overrides):
        defaults = {
            "filename": "test.pdf",
            "file_path": "/tmp/test.pdf",
            "llm_provider": "openai",
        }
        defaults.update(overrides)
        s = DBSession(**defaults)
        db_session.add(s)
        db_session.commit()
        db_session.refresh(s)
        return s

    return _make


@pytest.fixture
def make_card(db_session):
    """Factory: insert a `Card` row with overridable defaults.

    Default status is PENDING (the natural state for a freshly-generated
    card). Tests pass `session_id` (required) and any other overrides.
    """
    from backend.db.models import Card, CardStatus

    def _make(session_id, **overrides):
        defaults = {
            "session_id": session_id,
            "front": "Q",
            "back": "A",
            "tags": ["t1"],
            "status": CardStatus.PENDING.value,
        }
        defaults.update(overrides)
        c = Card(**defaults)
        db_session.add(c)
        db_session.commit()
        db_session.refresh(c)
        return c

    return _make


# ---------- R0 / RAG-v1 fixtures ----------
#
# Land alongside the M1-M7 fixtures. Per `RAG-DECISIONS.md` §7:
#   - `mock_embedding_response`: patches EmbeddingInterface.embed(...)
#     to return deterministic vectors (hash-derived from the input text).
#   - `mock_anthropic_stream`: async generator yielding pre-canned text
#     chunks for streaming tests.
#   - `tmp_paper`: creates a Paper + chunks in the test DB (no real
#     embeddings — R1 ingestion-on-upload writes those).


@pytest.fixture
def mock_embedding_response(monkeypatch):
    """Patch `EmbeddingInterface.embed` to return deterministic 1536-dim vectors.

    Each input text gets a stable hash-derived vector: floats live in
    [-1.0, 1.0), and two identical texts produce identical vectors
    (so dedupe tests stay stable). No SDK is constructed; no API call
    is made.

    Returns the spy `MagicMock` so tests can assert call counts or
    inspect args.
    """
    import hashlib

    spy = MagicMock()

    def _deterministic_embed(texts: list[str]) -> list[list[float]]:
        # Stable per-text vector. Uses sha256 expanded with index so we
        # cover the full 1536 dims without collisions across texts.
        out: list[list[float]] = []
        for t in texts:
            seed = int(hashlib.sha256(t.encode("utf-8")).hexdigest(), 16)
            vec = []
            for i in range(1536):
                # Pick a different byte-window of the hash per dim
                # (rotate by `i`), normalise to [-1.0, 1.0).
                v = ((seed >> (i % 200)) & 0xFFFF) / 0xFFFF * 2.0 - 1.0
                vec.append(v)
            out.append(vec)
        return out

    spy.side_effect = _deterministic_embed
    monkeypatch.setattr(
        "modules.embedding_interface.EmbeddingInterface.embed", spy
    )
    return spy


@pytest.fixture
def mock_anthropic_stream():
    """Return an async-context-manager factory yielding pre-canned text chunks.

    Tests that exercise streaming consume the factory's output as if it
    were `AsyncMessageStream` — i.e. `async with stream_ctx as s:
    async for t in s.text_stream: ...`.

    Usage:
        async def test_x(mock_anthropic_stream):
            stream_ctx = mock_anthropic_stream(["hello", " ", "world"])
            chunks = []
            async with stream_ctx as s:
                async for t in s.text_stream:
                    chunks.append(t)
            assert chunks == ["hello", " ", "world"]
    """

    class _FakeStream:
        def __init__(self, chunks):
            self._chunks = chunks

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        @property
        def text_stream(self):
            async def gen():
                for c in self._chunks:
                    yield c

            return gen()

    def _factory(chunks: list[str]):
        return _FakeStream(chunks)

    return _factory


@pytest.fixture
def tmp_paper(db_session):
    """Create a Paper + N chunks in the test DB (no embeddings).

    R0 only ships the schema, not the ingestion path. This fixture is
    the unit-test on-ramp for retrieval / paper-detail / explain tests
    in R1-R2-R3: it gives you a Paper row with some Chunks attached
    you can query against. Embeddings are NOT written — tests that need
    embeddings layer them via `mock_embedding_response` or write
    fixture vectors directly into `chunk_embeddings` via raw SQL.

    Returns the Paper instance. Chunks are accessible via
    `paper.chunks` (relationship). Defaults: 3 chunks, all
    `embedding_status='pending'`. Pass `n_chunks=...` or `**overrides`
    to customise.
    """
    from backend.db.models import Chunk, Paper

    def _make(n_chunks: int = 3, **overrides):
        defaults = {
            "title": "Attention Is All You Need",
            "authors": "Vaswani et al.",
            "year": 2017,
            "source": "upload",
            "file_path": "/tmp/attn.pdf",
        }
        defaults.update(overrides)
        paper = Paper(**defaults)
        db_session.add(paper)
        db_session.commit()
        db_session.refresh(paper)

        for i in range(n_chunks):
            chunk = Chunk(
                paper_id=paper.id,
                chunk_index=i,
                text=f"chunk-{i} text for {defaults['title']}",
                page_start=i + 1,
                page_end=i + 1,
                token_count=50,
                embedding_model_version="text-embedding-3-small",
                embedding_status="pending",
            )
            db_session.add(chunk)
        db_session.commit()
        db_session.refresh(paper)
        return paper

    return _make
