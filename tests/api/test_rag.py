"""Tests for `backend/api/v1/rag.py` (R2).

Covers the locked endpoint surface:
  - POST /api/v1/rag/query happy path with paper_id (single-paper).
  - POST /api/v1/rag/query happy path without paper_id (cross-library).
  - 422 on empty query.
  - 422 on invalid `top_k`.
  - 502 on a hallucinated `chunk_id` from the LLM.
  - JSON-shape validation (`citations` field surfaces).

Tests patch the LLM at the service-layer call site rather than at the
SDK level — the route owns HTTP semantics, the service owns the
LLM/embed plumbing, and tests at this layer just need a deterministic
service response.
"""

from __future__ import annotations

import struct
from unittest.mock import MagicMock

from sqlalchemy import text

from backend.db.models import Chunk, Paper


def _serialize_vec(vec: list[float]) -> bytes:
    return struct.pack(f"{len(vec)}f", *vec)


def _seed_paper_with_embeddings(
    db_session, title: str, chunk_texts: list[str], vec: list[float]
) -> tuple[Paper, list[int]]:
    paper = Paper(
        user_id=1,
        title=title,
        source="upload",
        file_path=f"/tmp/{title}.pdf",
    )
    db_session.add(paper)
    db_session.commit()
    db_session.refresh(paper)

    chunk_ids: list[int] = []
    for i, t in enumerate(chunk_texts):
        c = Chunk(
            user_id=1,
            paper_id=paper.id,
            chunk_index=i,
            text=t,
            page_start=i + 1,
            page_end=i + 1,
            token_count=len(t.split()),
            embedding_model_version="text-embedding-3-small",
            embedding_status="ready",
        )
        db_session.add(c)
        db_session.commit()
        db_session.refresh(c)
        chunk_ids.append(c.id)
        db_session.execute(
            text(
                "INSERT INTO chunk_embeddings(chunk_id, embedding) "
                "VALUES (:cid, :e)"
            ),
            {"cid": c.id, "e": _serialize_vec(vec)},
        )
    db_session.commit()
    return paper, chunk_ids


def _patch_embed(monkeypatch, vec: list[float]) -> MagicMock:
    fake = MagicMock()
    fake.embed.return_value = [vec]
    monkeypatch.setattr(
        "backend.services.rag_service.EmbeddingInterface",
        lambda **_kwargs: fake,
    )
    return fake


def _patch_llm(monkeypatch, response: dict) -> MagicMock:
    fake = MagicMock()
    fake.generate_structured_output.return_value = response
    monkeypatch.setattr(
        "backend.services.rag_service.LLMInterface",
        lambda **_kwargs: fake,
    )
    return fake


# ---------- Happy paths ----------


def test_rag_query_happy_path_with_paper_id(client, db_session, monkeypatch):
    v = [0.5 / (1536**0.5)] * 1536
    paper, [cid] = _seed_paper_with_embeddings(
        db_session, "P1", ["multi-head attention chunk text"], v
    )
    _patch_embed(monkeypatch, v)
    _patch_llm(
        monkeypatch,
        {
            "answer": "Attention attends jointly.",
            "citations": [
                {
                    "chunk_id": cid,
                    "paper_id": paper.id,
                    "page": 1,
                    "quote": "multi-head attention chunk text",
                }
            ],
        },
    )

    resp = client.post(
        "/api/v1/rag/query",
        json={"query": "What is attention?", "paper_id": paper.id},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["answer"] == "Attention attends jointly."
    assert len(body["citations"]) == 1
    assert body["citations"][0]["chunk_id"] == cid
    assert body["citations"][0]["paper_id"] == paper.id
    assert body["citations"][0]["page"] == 1
    assert body["citations"][0]["quote"] == "multi-head attention chunk text"


def test_rag_query_happy_path_without_paper_id(client, db_session, monkeypatch):
    v = [0.5 / (1536**0.5)] * 1536
    paper, [cid] = _seed_paper_with_embeddings(
        db_session, "P2", ["bert pretraining"], v
    )
    _patch_embed(monkeypatch, v)
    _patch_llm(
        monkeypatch,
        {
            "answer": "BERT uses MLM.",
            "citations": [
                {
                    "chunk_id": cid,
                    "paper_id": paper.id,
                    "page": 1,
                    "quote": "bert pretraining",
                }
            ],
        },
    )

    resp = client.post(
        "/api/v1/rag/query",
        json={"query": "What does BERT do?"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["answer"] == "BERT uses MLM."
    assert len(body["citations"]) == 1


def test_rag_query_with_explicit_top_k(client, db_session, monkeypatch):
    v = [0.5 / (1536**0.5)] * 1536
    paper, _ = _seed_paper_with_embeddings(
        db_session, "TK", [f"c-{i}" for i in range(5)], v
    )
    _patch_embed(monkeypatch, v)
    _patch_llm(
        monkeypatch,
        {"answer": "ok", "citations": []},
    )

    resp = client.post(
        "/api/v1/rag/query",
        json={"query": "x", "paper_id": paper.id, "top_k": 2},
    )
    assert resp.status_code == 200


# ---------- Validation errors ----------


def test_rag_query_empty_query_returns_422(client):
    resp = client.post(
        "/api/v1/rag/query",
        json={"query": "   "},
    )
    assert resp.status_code == 422


def test_rag_query_missing_query_returns_422(client):
    resp = client.post(
        "/api/v1/rag/query",
        json={"paper_id": 1},
    )
    assert resp.status_code == 422


def test_rag_query_invalid_top_k_returns_422(client):
    resp = client.post(
        "/api/v1/rag/query",
        json={"query": "x", "top_k": 0},
    )
    assert resp.status_code == 422


def test_rag_query_top_k_too_large_returns_422(client):
    resp = client.post(
        "/api/v1/rag/query",
        json={"query": "x", "top_k": 100},
    )
    assert resp.status_code == 422


# ---------- Hallucinated citation -> 502 ----------


def test_rag_query_returns_502_on_hallucinated_chunk_id(
    client, db_session, monkeypatch
):
    v = [0.5 / (1536**0.5)] * 1536
    paper, [cid] = _seed_paper_with_embeddings(
        db_session, "H", ["legit"], v
    )
    _patch_embed(monkeypatch, v)
    _patch_llm(
        monkeypatch,
        {
            "answer": "Lying.",
            "citations": [
                {
                    "chunk_id": cid + 9999,  # not in retrieved set
                    "paper_id": paper.id,
                    "page": 1,
                    "quote": "fake",
                }
            ],
        },
    )

    resp = client.post(
        "/api/v1/rag/query",
        json={"query": "x", "paper_id": paper.id},
    )
    assert resp.status_code == 502
    assert "hallucinat" in resp.json()["detail"].lower() or \
        "regenerate" in resp.json()["detail"].lower()


# ---------- No retrieval -> server still answers (the model just says so) ----------


def test_rag_query_with_empty_corpus_returns_200(client, db_session, monkeypatch):
    """No papers exist; LLM returns the no-passages refusal answer."""
    v = [0.5 / (1536**0.5)] * 1536
    _patch_embed(monkeypatch, v)
    _patch_llm(
        monkeypatch,
        {"answer": "The passages do not contain the answer.", "citations": []},
    )

    resp = client.post(
        "/api/v1/rag/query",
        json={"query": "anything"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["citations"] == []
