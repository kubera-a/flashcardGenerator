"""Unit tests for `backend/services/paper_service.py`.

Layer focus: service functions that the API routes call. These tests
exercise the SQLAlchemy session + EmbeddingInterface integration
directly, mocking the embedding endpoint via `mock_embedding_response`
to avoid network. The route-level happy paths live in
`tests/api/test_papers.py`; this file covers the unit-level edges:
graceful degradation on embedding failure, the .bib parsing branch,
the get/delete helpers.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from sqlalchemy import text

from backend.db.models import Chunk, Paper
from backend.services import paper_service

BIB_SAMPLE = """
@article{vaswani2017attention,
  title={Attention is all you need},
  author={Vaswani, Ashish and Shazeer, Noam and Parmar, Niki},
  year={2017},
  journal={NeurIPS}
}
@inproceedings{devlin2019bert,
  title={{BERT}: Pre-training of Deep Bidirectional Transformers},
  author={Devlin, Jacob and Chang, Ming-Wei},
  year={2019},
  booktitle={NAACL}
}
"""


# ---------- create_paper_from_bib ----------


def test_create_paper_from_bib_creates_one_paper_per_entry(db_session):
    papers, warnings = paper_service.create_paper_from_bib(db_session, BIB_SAMPLE)
    assert len(papers) == 2
    assert warnings == []
    titles = {p.title for p in papers}
    assert "Attention is all you need" in titles
    # BibTeX preserves the {BERT} brace-protected braces — `.strip("{}")`
    # only strips outermost; nested braces survive (acceptable for v1).
    assert any("BERT" in t for t in titles)
    # All bib papers have source='bib' and no file_path.
    for p in papers:
        assert p.source == "bib"
        assert p.file_path is None
        assert p.user_id == 1
        # source_metadata must include the bib key for round-trip.
        assert p.source_metadata is not None
        assert "key" in p.source_metadata


def test_create_paper_from_bib_year_parses_to_int(db_session):
    papers, _warnings = paper_service.create_paper_from_bib(db_session, BIB_SAMPLE)
    years = {p.year for p in papers}
    assert 2017 in years and 2019 in years


def test_create_paper_from_bib_empty_input_returns_empty(db_session):
    papers, warnings = paper_service.create_paper_from_bib(db_session, "")
    assert papers == []
    assert warnings == []


def test_create_paper_from_bib_skips_entries_without_title(db_session):
    """An untitled .bib entry is SKIPPED with a warning (no silent
    `(untitled)` row). See CRITIQUE-r1.md #6."""
    bib_with_untitled = """
@misc{noTitleKey,
  author={Anon.},
  year={2025}
}
@article{has_title,
  title={The Real One},
  author={Author, A.},
  year={2024}
}
"""
    papers, warnings = paper_service.create_paper_from_bib(
        db_session, bib_with_untitled
    )
    # Only the titled entry survives.
    assert len(papers) == 1
    assert papers[0].title == "The Real One"
    # The untitled one shows up in warnings with its bib key.
    assert any("noTitleKey" in w for w in warnings)


# ---------- create_paper_from_metadata ----------


def test_create_paper_from_metadata_minimum_fields(db_session):
    paper = paper_service.create_paper_from_metadata(
        db_session, {"title": "Hand-typed Note"}
    )
    assert paper.id is not None
    assert paper.title == "Hand-typed Note"
    assert paper.source == "manual"
    assert paper.file_path is None


def test_create_paper_from_metadata_raises_without_title(db_session):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc_info:
        paper_service.create_paper_from_metadata(db_session, {})
    assert exc_info.value.status_code == 400


# ---------- list_papers / get_paper / delete_paper ----------


def test_list_papers_returns_empty_when_no_papers(db_session):
    out = paper_service.list_papers(db_session)
    assert out["items"] == []
    assert out["total"] == 0
    assert out["page"] == 1


def test_list_papers_paginates(db_session, tmp_paper):
    # Seed 3 papers, then page_size=2 → first page has 2, total=3.
    tmp_paper(title="A")
    tmp_paper(title="B")
    tmp_paper(title="C")
    out = paper_service.list_papers(db_session, page=1, page_size=2)
    assert out["total"] == 3
    assert len(out["items"]) == 2


def test_list_papers_filters_by_source(db_session, tmp_paper):
    tmp_paper(title="PDF1", source="upload")
    tmp_paper(title="Bib1", source="bib")
    out = paper_service.list_papers(db_session, source="bib")
    assert out["total"] == 1
    assert out["items"][0].title == "Bib1"


def test_list_papers_search_matches_title_case_insensitive(db_session, tmp_paper):
    tmp_paper(title="Attention Mechanisms Explained")
    tmp_paper(title="BERT Pre-training")
    out = paper_service.list_papers(db_session, search="attention")
    assert out["total"] == 1
    assert "Attention" in out["items"][0].title


def test_get_paper_returns_404_for_missing(db_session):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc_info:
        paper_service.get_paper(db_session, paper_id=999)
    assert exc_info.value.status_code == 404


def test_delete_paper_cascades_to_chunks_and_embeddings(db_session, tmp_paper):
    """Deleting a Paper removes its chunks (FK) and chunk_embeddings (trigger)."""
    import struct

    paper = tmp_paper(n_chunks=3, title="Doomed Paper")
    chunk_ids = [c.id for c in paper.chunks]

    # Seed embedding rows so we can prove the trigger fires.
    for cid in chunk_ids:
        vec = [0.1] * 1536
        db_session.execute(
            text("INSERT INTO chunk_embeddings(chunk_id, embedding) VALUES (:c, :e)"),
            {"c": cid, "e": struct.pack(f"{len(vec)}f", *vec)},
        )
    db_session.commit()

    pre_emb = db_session.execute(
        text("SELECT count(*) FROM chunk_embeddings")
    ).scalar()
    assert pre_emb == 3

    paper_service.delete_paper(db_session, paper.id)

    assert db_session.query(Paper).filter(Paper.id == paper.id).first() is None
    assert (
        db_session.query(Chunk).filter(Chunk.paper_id == paper.id).count() == 0
    )
    post_emb = db_session.execute(
        text("SELECT count(*) FROM chunk_embeddings")
    ).scalar()
    assert post_emb == 0


# ---------- Embedding graceful degradation ----------


def test_embed_failure_marks_chunks_failed_not_ready(db_session, monkeypatch, tmp_paper):
    """When EmbeddingInterface.embed raises, status flips to 'failed' (not 'ready').

    This is the locked R1 behaviour per RAG-DECISIONS §2.2 — the Paper
    row survives, but the embedding step is recorded as failed so a
    future backfill cron can sweep without re-uploading the file.
    """
    paper = tmp_paper(n_chunks=2)
    chunks = paper.chunks

    # Replace EmbeddingInterface entirely — both __init__ and embed.
    fake = MagicMock()
    fake.embed.side_effect = RuntimeError("embedding API down")
    monkeypatch.setattr(
        "backend.services.paper_service.EmbeddingInterface",
        lambda **_kwargs: fake,
    )

    paper_service._embed_and_store_chunks(db_session, list(chunks))

    db_session.refresh(chunks[0])
    db_session.refresh(chunks[1])
    assert chunks[0].embedding_status == "failed"
    assert chunks[1].embedding_status == "failed"


def test_embed_success_marks_chunks_ready_and_inserts_blobs(
    db_session, monkeypatch, tmp_paper
):
    """Successful embed flips to 'ready' AND inserts into chunk_embeddings."""
    paper = tmp_paper(n_chunks=2)
    chunks = list(paper.chunks)

    fake = MagicMock()
    fake.embed.return_value = [[0.1] * 1536, [0.2] * 1536]
    monkeypatch.setattr(
        "backend.services.paper_service.EmbeddingInterface",
        lambda **_kwargs: fake,
    )

    paper_service._embed_and_store_chunks(db_session, chunks)

    for c in chunks:
        db_session.refresh(c)
        assert c.embedding_status == "ready"

    n_emb = db_session.execute(
        text("SELECT count(*) FROM chunk_embeddings WHERE chunk_id IN (:a, :b)"),
        {"a": chunks[0].id, "b": chunks[1].id},
    ).scalar()
    assert n_emb == 2


def test_embed_empty_list_is_noop(db_session, monkeypatch):
    """Empty chunk list shouldn't even construct the embedding client."""
    fake_cls = MagicMock()
    monkeypatch.setattr(
        "backend.services.paper_service.EmbeddingInterface", fake_cls
    )
    paper_service._embed_and_store_chunks(db_session, [])
    fake_cls.assert_not_called()


def test_storage_loop_failure_rolls_back_and_marks_failed(
    db_session, monkeypatch, tmp_paper
):
    """If `INSERT INTO chunk_embeddings` raises mid-loop, the partial
    inserts roll back and every chunk ends up at status='failed'.

    Targets the Cycle 2 catch in CRITIQUE-r1-cycle2.md #C2-1: the
    Cycle 1 fix to #3 added a rollback-then-refetch recovery path,
    but there was no test exercising it. This test wires that path
    end-to-end by:
      1. Letting the embed call succeed (returns 3 vectors).
      2. Making the THIRD `INSERT INTO chunk_embeddings` raise.
      3. Asserting (a) no exception propagates, (b) zero
         chunk_embeddings rows remain (rollback worked), (c) every
         chunk is at status='failed'.
    """
    paper = tmp_paper(n_chunks=3)
    chunks = list(paper.chunks)

    fake = MagicMock()
    fake.embed.return_value = [[0.1] * 1536, [0.2] * 1536, [0.3] * 1536]
    monkeypatch.setattr(
        "backend.services.paper_service.EmbeddingInterface",
        lambda **_kwargs: fake,
    )

    # Wrap `db.execute` to fail on the 3rd call to chunk_embeddings
    # insert. We can't just patch `session.execute` directly because
    # SQLAlchemy uses it for many things; instead, count chunk-embedding
    # INSERT calls and raise on N==3.
    original_execute = db_session.execute
    call_state = {"n_inserts": 0}

    def failing_execute(stmt, *args, **kwargs):
        # Detect chunk_embeddings inserts via the compiled SQL text.
        stmt_str = str(stmt)
        if "chunk_embeddings" in stmt_str and "INSERT" in stmt_str.upper():
            call_state["n_inserts"] += 1
            if call_state["n_inserts"] >= 3:
                raise RuntimeError(
                    "simulated storage failure on 3rd chunk_embeddings INSERT"
                )
        return original_execute(stmt, *args, **kwargs)

    monkeypatch.setattr(db_session, "execute", failing_execute)

    # No exception should propagate.
    paper_service._embed_and_store_chunks(db_session, chunks)

    # After rollback + re-fetch, every chunk is at status='failed'.
    # Restore the real execute so we can query freely.
    monkeypatch.setattr(db_session, "execute", original_execute)
    for c in chunks:
        db_session.refresh(c)
        assert (
            c.embedding_status == "failed"
        ), f"chunk {c.id} stuck at status={c.embedding_status!r}"

    # Partial chunk_embeddings inserts rolled back — zero rows remain
    # for any of these chunk IDs.
    chunk_ids = [c.id for c in chunks]
    placeholders = ",".join(str(i) for i in chunk_ids)
    n_emb = db_session.execute(
        text(f"SELECT count(*) FROM chunk_embeddings WHERE chunk_id IN ({placeholders})")
    ).scalar()
    assert n_emb == 0, f"expected rollback to discard all inserts, got {n_emb}"
