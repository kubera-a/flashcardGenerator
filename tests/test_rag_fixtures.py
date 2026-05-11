"""
Smoke tests for the three R0 / RAG-v1 fixtures in tests/conftest.py.

Per `RAG-DECISIONS.md` §7:

  - `mock_embedding_response` returns deterministic 1536-dim vectors.
  - `mock_anthropic_stream` factory yields an async-context yielding
    pre-canned chunks.
  - `tmp_paper` creates a Paper + chunks in the test DB.

These tests pin the fixtures' contracts so later milestones can rely
on them without reading the implementation.
"""

from __future__ import annotations

# ---------- mock_embedding_response ----------


def test_mock_embedding_response_returns_1536_dim_vectors(mock_embedding_response):
    """Patched embed() returns 1536-dim vectors per text."""
    from modules.embedding_interface import EmbeddingInterface

    # `EmbeddingInterface.__init__` is bypassed by patching .embed at
    # the class level — but constructing it still runs __init__. The
    # autouse set_test_api_keys fixture provides the keys; we just need
    # to avoid real client construction.
    ei = EmbeddingInterface(provider="openai")
    vecs = ei.embed(["alpha", "beta"])
    assert len(vecs) == 2
    assert len(vecs[0]) == 1536
    assert len(vecs[1]) == 1536


def test_mock_embedding_response_is_deterministic(mock_embedding_response):
    """Same input text produces the same vector across two calls."""
    from modules.embedding_interface import EmbeddingInterface

    ei = EmbeddingInterface(provider="openai")
    v1 = ei.embed(["hello"])[0]
    v2 = ei.embed(["hello"])[0]
    assert v1 == v2


def test_mock_embedding_response_distinct_for_distinct_text(mock_embedding_response):
    """Different texts produce different vectors."""
    from modules.embedding_interface import EmbeddingInterface

    ei = EmbeddingInterface(provider="openai")
    v_hello = ei.embed(["hello"])[0]
    v_world = ei.embed(["world"])[0]
    assert v_hello != v_world


# ---------- mock_anthropic_stream ----------


async def test_mock_anthropic_stream_yields_chunks_in_order(mock_anthropic_stream):
    """Factory builds an async-context whose text_stream yields the given chunks."""
    ctx = mock_anthropic_stream(["a", "b", "c"])
    chunks = []
    async with ctx as s:
        async for t in s.text_stream:
            chunks.append(t)
    assert chunks == ["a", "b", "c"]


async def test_mock_anthropic_stream_empty(mock_anthropic_stream):
    """Empty list yields no chunks."""
    ctx = mock_anthropic_stream([])
    async with ctx as s:
        chunks = [t async for t in s.text_stream]
    assert chunks == []


# ---------- tmp_paper ----------


def test_tmp_paper_creates_paper_with_default_chunks(tmp_paper, db_session):
    """Default tmp_paper has 3 pending chunks attached."""
    from backend.db.models import Chunk, Paper

    paper = tmp_paper()
    assert paper.id is not None
    # Round-trip via the DB to make sure persistence works.
    found = db_session.query(Paper).filter(Paper.id == paper.id).one()
    assert found.title == "Attention Is All You Need"
    assert found.user_id == 1  # default per RAG-DECISIONS §3
    chunks = db_session.query(Chunk).filter(Chunk.paper_id == paper.id).all()
    assert len(chunks) == 3
    assert all(c.embedding_status == "pending" for c in chunks)
    assert all(c.embedding_model_version == "text-embedding-3-small" for c in chunks)


def test_tmp_paper_n_chunks_override(tmp_paper, db_session):
    """tmp_paper(n_chunks=5) gives you five chunks."""
    from backend.db.models import Chunk

    paper = tmp_paper(n_chunks=5)
    chunks = db_session.query(Chunk).filter(Chunk.paper_id == paper.id).all()
    assert len(chunks) == 5
    # chunk_index sequence is 0..4
    indices = sorted(c.chunk_index for c in chunks)
    assert indices == [0, 1, 2, 3, 4]


def test_tmp_paper_overrides_apply(tmp_paper, db_session):
    """kwargs override the defaults on the Paper row."""
    from backend.db.models import Paper

    paper = tmp_paper(title="Custom Title", authors="Anon", year=2024, source="bib")
    found = db_session.query(Paper).filter(Paper.id == paper.id).one()
    assert found.title == "Custom Title"
    assert found.authors == "Anon"
    assert found.year == 2024
    assert found.source == "bib"
