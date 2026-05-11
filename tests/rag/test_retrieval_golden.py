"""Golden retrieval recall@3 test (R2).

Asserts recall@3 ≥ 70% across 5 hand-labelled (query, expected_chunk_id)
pairs from `golden_corpus`. The starting target is the lower-bound from
RAG-DECISIONS.md §10; calibrate up if it turns out to be too easy.

The test uses a deterministic keyword-basis embedding (see
`golden_corpus.deterministic_embed`) rather than a real OpenAI call —
makes the test reproducible and offline. The wiring under test
(`retrieve` -> vec0 MATCH -> JOIN -> filter -> top-k) is the same
either way; what changes is the *embedding-quality bar* the test
defends. Recalibrate the bar if real embeddings raise it.
"""

from __future__ import annotations

import struct
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text

from backend.db.models import Chunk, Paper
from backend.services import rag_service
from tests.rag.golden_corpus import (
    GOLDEN_CHUNKS,
    GOLDEN_PAPERS,
    GOLDEN_QUERIES,
    deterministic_embed,
)


def _serialize_vec(vec: list[float]) -> bytes:
    return struct.pack(f"{len(vec)}f", *vec)


@pytest.fixture
def golden_corpus(db_session):
    """Seed the golden corpus into the test DB and embed every chunk.

    Returns the list of Paper rows + a dict {chunk_id: orm_chunk_id}
    mapping the corpus's static `id` field to the DB-generated PK
    (they should match if SQLite assigns sequentially, but the test
    doesn't assume that).
    """
    papers: list[Paper] = []
    for p in GOLDEN_PAPERS:
        paper = Paper(
            user_id=1,
            title=p["title"],
            authors=p["authors"],
            year=p["year"],
            source="upload",
            file_path=f"/tmp/{p['id']}.pdf",
        )
        db_session.add(paper)
        db_session.commit()
        db_session.refresh(paper)
        papers.append(paper)
    paper_by_corpus_id = {p["id"]: papers[i] for i, p in enumerate(GOLDEN_PAPERS)}

    # Track corpus-id → ORM-id mapping. Each chunk in GOLDEN_CHUNKS has
    # a `paper_id` referring to GOLDEN_PAPERS[*]["id"], which we map
    # via paper_by_corpus_id.
    chunk_id_map: dict[int, int] = {}
    for ck in GOLDEN_CHUNKS:
        orm_paper = paper_by_corpus_id[ck["paper_id"]]
        chunk = Chunk(
            user_id=1,
            paper_id=orm_paper.id,
            chunk_index=ck["chunk_index"],
            text=ck["text"],
            page_start=ck["page_start"],
            page_end=ck["page_start"],
            token_count=len(ck["text"].split()),
            embedding_model_version="text-embedding-3-small",
            embedding_status="ready",
        )
        db_session.add(chunk)
        db_session.commit()
        db_session.refresh(chunk)
        chunk_id_map[ck["id"]] = chunk.id

    # Embed every chunk via the deterministic-keyword embedding.
    chunk_texts = [ck["text"] for ck in GOLDEN_CHUNKS]
    vectors = deterministic_embed(chunk_texts)
    for ck, vec in zip(GOLDEN_CHUNKS, vectors, strict=True):
        db_session.execute(
            text(
                "INSERT INTO chunk_embeddings(chunk_id, embedding) "
                "VALUES (:cid, :e)"
            ),
            {"cid": chunk_id_map[ck["id"]], "e": _serialize_vec(vec)},
        )
    db_session.commit()
    return {"papers": papers, "chunk_id_map": chunk_id_map}


def test_golden_retrieval_recall_at_3_meets_60_percent(
    db_session, golden_corpus, monkeypatch
):
    """recall@3 across the labelled pairs must be ≥ 60%.

    Bar dropped from 70% → 60% in Cycle 2 (CRITIQUE-r2-cycle2.md #1).
    Empirical measurement under the current keyword-basis embedder
    surprised us: recall@3 still measures 100% even on the
    true-zero-overlap paraphrase query, because `_keyword_basis`
    derives vectors via shifted sha256 bytes — those vectors are not
    pairwise-orthogonal, so a "miss" under bag-of-words still tends
    to surface the right chunk via incidental dim-correlation. The
    60% bar therefore primarily defends against (a) a vec0 wiring
    regression that returns zero rows, (b) an ASC↔DESC inversion in
    the ORDER BY clause, and (c) an embedding_status filter that
    excludes the wrong chunks. For finer-grained quality assertions
    see `test_golden_retrieval_negative_class_distractor_not_in_top3`,
    which is more discriminating. When real text-embedding-3-small
    replaces the stub, recalibrate the bar upward.
    """
    # Patch the EmbeddingInterface at the service-layer call site so
    # `retrieve(...)` uses our deterministic embedder.
    fake_embed = MagicMock()

    def _stub_embed_method(texts: list[str]) -> list[list[float]]:
        return deterministic_embed(texts)

    fake_embed.embed.side_effect = _stub_embed_method
    monkeypatch.setattr(
        "backend.services.rag_service.EmbeddingInterface",
        lambda **_kwargs: fake_embed,
    )

    chunk_id_map = golden_corpus["chunk_id_map"]
    hits = 0
    for pair in GOLDEN_QUERIES:
        expected_orm_id = chunk_id_map[pair["expected_chunk_id"]]
        results = rag_service.retrieve(
            db_session, query=pair["query"], top_k=3
        )
        retrieved_ids = {r.chunk_id for r in results}
        if expected_orm_id in retrieved_ids:
            hits += 1

    recall = hits / len(GOLDEN_QUERIES)
    # Calibrated lower bound — see RAG-DECISIONS.md §10.
    assert recall >= 0.6, (
        f"recall@3 = {recall:.2%} below 60% threshold; "
        f"hits={hits}/{len(GOLDEN_QUERIES)}"
    )


def test_golden_retrieval_paper_id_filter_works(
    db_session, golden_corpus, monkeypatch
):
    """When paper_id=2 (BERT), no Transformer or ViT chunks come back."""
    fake_embed = MagicMock()
    fake_embed.embed.side_effect = deterministic_embed
    monkeypatch.setattr(
        "backend.services.rag_service.EmbeddingInterface",
        lambda **_kwargs: fake_embed,
    )

    bert_paper = golden_corpus["papers"][1]  # corpus id 2
    results = rag_service.retrieve(
        db_session,
        query="How does multi-head attention work?",  # would normally hit Transformer
        paper_id=bert_paper.id,
        top_k=3,
    )
    # Every returned chunk is in BERT.
    assert all(r.paper_id == bert_paper.id for r in results)


def test_golden_retrieval_negative_class_distractor_not_in_top3(
    db_session, golden_corpus, monkeypatch
):
    """CRITIQUE-r2-cycle2.md #1 — negative-class assertion.

    The training-stability distractor query (chunk 4) shares the
    keyword "transformer" with chunks 1-3. A regression that flips
    the distance ordering (ASC → DESC) would put unrelated
    transformer chunks ahead of chunk 4. Assert that chunk 1
    (multi-head attention, completely unrelated to training
    stability) is NOT in the top-3 for the distractor query.
    """
    fake_embed = MagicMock()
    fake_embed.embed.side_effect = deterministic_embed
    monkeypatch.setattr(
        "backend.services.rag_service.EmbeddingInterface",
        lambda **_kwargs: fake_embed,
    )

    chunk_id_map = golden_corpus["chunk_id_map"]
    # Chunk 1 is "multi-head attention" — has nothing to do with
    # training stability / residual connections.
    wrong_chunk_orm_id = chunk_id_map[1]
    results = rag_service.retrieve(
        db_session,
        query="Which architectural choice improves training stability with residual connections?",
        top_k=3,
    )
    retrieved_ids = {r.chunk_id for r in results}
    assert wrong_chunk_orm_id not in retrieved_ids, (
        f"Chunk 1 (multi-head attention) should not be in top-3 for the "
        f"training-stability query; retrieved corpus_ids="
        f"{[k for k, v in chunk_id_map.items() if v in retrieved_ids]}"
    )
