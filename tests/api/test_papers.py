"""Tests for `backend/api/v1/papers.py` (R1).

Covers the ten scenarios in the R1 spec:

  1. PDF upload happy path (uses tmp_pdf + mock_embedding_response)
  2. Idempotent re-upload (same filename → distinct Paper rows)
  3. `.bib` upload (multi-entry inline)
  4. Metadata-only JSON creation
  5. List with no filters
  6. List filtered by search='Vaswani'
  7. List filtered by source='upload'
  8. Detail returns chunks
  9. Detail 404 on missing
 10. Delete cascade — chunks + chunk_embeddings rows vanish

All tests use the `client` + `db_session` fixtures from
`tests/conftest.py`. PDF text extraction would normally need a real PDF
with real text — for the upload happy path we patch
`pdf_processor.PDFProcessor.extract_text_pdfminer` to return a fixed
multi-paragraph string. This keeps the test deterministic and decoupled
from pdfminer's quirks.
"""

from __future__ import annotations

import io
import struct
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text

from backend.db.models import Chunk, Paper


# ---------- helpers ----------


def _patch_pdf_extraction(
    monkeypatch,
    body: str = (
        "This is the first paragraph of the test document.\n\n"
        "This is the second paragraph with additional content."
    ),
) -> None:
    """Force PDFProcessor to return our canned text instead of running pdfminer.

    The default body fits in two paragraphs, which `segment_content`
    keeps as a single chunk (size < CHUNK_SIZE = 12000). For tests that
    need multiple chunks, pass a body with more paragraphs.
    """
    monkeypatch.setattr(
        "modules.pdf_processor.PDFProcessor.extract_text_pdfminer",
        lambda self, path: body,
    )


def _patch_embed_success(monkeypatch, dim: int = 1536) -> MagicMock:
    """Replace EmbeddingInterface with a stub that returns deterministic vectors."""
    fake = MagicMock()
    fake.embed.side_effect = lambda texts: [[0.1 * (i + 1)] * dim for i in range(len(texts))]
    monkeypatch.setattr(
        "backend.services.paper_service.EmbeddingInterface",
        lambda **_kwargs: fake,
    )
    return fake


def _multipart_pdf(filename: str = "sample.pdf") -> dict:
    """Build a multipart payload for a fake PDF — bytes are arbitrary because
    extraction is patched.
    """
    return {"file": (filename, io.BytesIO(b"%PDF-1.4\n%fake\n"), "application/pdf")}


BIB_TWO_ENTRIES = """
@article{vaswani2017,
  title={Attention Is All You Need},
  author={Vaswani et al.},
  year={2017}
}
@inproceedings{devlin2019,
  title={BERT Pre-training},
  author={Devlin, Jacob},
  year={2019}
}
"""


# ---------- 1. PDF upload happy path ----------


def test_upload_pdf_creates_paper_chunks_and_embeddings(
    client, db_session, monkeypatch
):
    _patch_pdf_extraction(
        monkeypatch,
        (
            "This is paragraph A with enough length to survive cleaning.\n\n"
            "This is paragraph B with enough length to survive cleaning.\n\n"
            "This is paragraph C with enough length to survive cleaning."
        ),
    )
    _patch_embed_success(monkeypatch)

    resp = client.post("/api/v1/papers/", files=_multipart_pdf("attn.pdf"))
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    # CRITIQUE-r1-cycle2.md #C2-7: with the Cycle 1 polymorphic
    # response_model `PaperResponse | PaperBibUploadResponse`, the PDF
    # path MUST surface as singular PaperResponse — not the bib-shape
    # envelope. If union discrimination ever flips, these top-level
    # keys disappear (they'd live under `items[0]` instead), and the
    # downstream `payload["source"]` would KeyError.
    assert "items" not in payload, f"PDF response should be singular: {payload}"
    assert "parse_warnings" not in payload
    assert payload["source"] == "upload"
    assert payload["title"]  # title derived from filename if no PDF meta
    assert payload["chunks_count"] >= 1
    # embedding_status_summary should be all 'ready' (we patched success).
    assert payload["embedding_status_summary"]["ready"] >= 1
    assert payload["embedding_status_summary"]["failed"] == 0

    # The chunk_embeddings table got a row per chunk.
    paper = db_session.query(Paper).filter(Paper.id == payload["id"]).first()
    chunk_ids = [c.id for c in paper.chunks]
    n_emb = db_session.execute(
        text(
            "SELECT count(*) FROM chunk_embeddings "
            f"WHERE chunk_id IN ({','.join(str(c) for c in chunk_ids)})"
        )
    ).scalar()
    assert n_emb == len(chunk_ids)


# ---------- 2. Idempotent re-upload — distinct Paper rows ----------


def test_upload_pdf_same_filename_creates_distinct_paper(
    client, db_session, monkeypatch
):
    _patch_pdf_extraction(monkeypatch)
    _patch_embed_success(monkeypatch)

    r1 = client.post("/api/v1/papers/", files=_multipart_pdf("dup.pdf"))
    r2 = client.post("/api/v1/papers/", files=_multipart_pdf("dup.pdf"))
    assert r1.status_code == 200 and r2.status_code == 200
    id1 = r1.json()["id"]
    id2 = r2.json()["id"]
    assert id1 != id2
    # Both rows persisted.
    assert db_session.query(Paper).count() == 2


# ---------- 3. .bib upload ----------


def test_upload_bib_creates_metadata_only_papers(client, db_session):
    resp = client.post(
        "/api/v1/papers/",
        files={"file": ("library.bib", BIB_TWO_ENTRIES, "text/x-bibtex")},
    )
    assert resp.status_code == 200
    # CRITIQUE-r1.md #2 (Cycle 1 fix): the response now returns ALL
    # parsed papers via PaperBibUploadResponse — earlier R1 returned
    # only items[0] under a singular PaperResponse model.
    body = resp.json()
    assert "items" in body, f"expected multi-paper shape, got: {body}"
    assert body["total"] == 2
    assert len(body["items"]) == 2
    assert body.get("parse_warnings", []) == []

    # DB state matches the response surface.
    bib_papers = db_session.query(Paper).filter(Paper.source == "bib").all()
    assert len(bib_papers) == 2
    for p in bib_papers:
        assert p.file_path is None
        assert p.chunks == []


def test_upload_bib_surfaces_parse_warnings_for_untitled_entries(
    client, db_session
):
    """A .bib with mixed titled + untitled entries returns titled papers
    plus a warning list naming the skipped bib keys. See CRITIQUE-r1.md #6.
    """
    mixed_bib = """
@misc{skipped,
  author={Anon.},
  year={2025}
}
@article{kept,
  title={The Kept Paper},
  author={Author, A.},
  year={2024}
}
"""
    resp = client.post(
        "/api/v1/papers/",
        files={"file": ("mixed.bib", mixed_bib, "text/x-bibtex")},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    assert body["items"][0]["title"] == "The Kept Paper"
    assert any("skipped" in w for w in body["parse_warnings"])


# ---------- 4. Metadata-only JSON creation ----------


def test_create_paper_from_json_metadata(client, db_session):
    resp = client.post(
        "/api/v1/papers/",
        json={"title": "Hand-typed Reference", "authors": "Anon.", "year": 2024},
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["title"] == "Hand-typed Reference"
    assert payload["source"] == "manual"
    assert payload["file_path"] is None
    assert payload["chunks_count"] == 0


def test_create_paper_from_json_rejects_missing_title(client):
    resp = client.post("/api/v1/papers/", json={"authors": "Anon."})
    # FastAPI/Pydantic validation surfaces as 422; the route's own
    # title-missing check would have been 400 but the schema validation
    # fires first.
    assert resp.status_code in (400, 422)


# ---------- 5–7. List endpoint ----------


def test_list_papers_returns_paginated_envelope(client, db_session, tmp_paper):
    tmp_paper(title="One")
    tmp_paper(title="Two")
    resp = client.get("/api/v1/papers/")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 2
    assert len(data["items"]) == 2
    assert data["page"] == 1


def test_list_papers_filters_by_search(client, db_session, tmp_paper):
    tmp_paper(title="Attention Is All You Need", authors="Vaswani et al.")
    tmp_paper(title="BERT", authors="Devlin")
    resp = client.get("/api/v1/papers/?search=Vaswani")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 1
    assert "Vaswani" in (data["items"][0]["authors"] or "")


def test_list_papers_filters_by_source(client, db_session, tmp_paper):
    tmp_paper(title="A", source="upload")
    tmp_paper(title="B", source="bib")
    resp = client.get("/api/v1/papers/?source=upload")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 1
    assert data["items"][0]["source"] == "upload"


# ---------- 8. Detail with chunks ----------


def test_get_paper_returns_chunks(client, db_session, tmp_paper):
    paper = tmp_paper(n_chunks=4)
    resp = client.get(f"/api/v1/papers/{paper.id}")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["chunks"]) == 4
    assert data["chunks_count"] == 4
    # Chunks are ordered by chunk_index ascending — relationship default,
    # plus the test fixture inserts in index order anyway.
    assert data["chunks"][0]["chunk_index"] == 0


def test_get_chunks_endpoint(client, db_session, tmp_paper):
    paper = tmp_paper(n_chunks=2)
    resp = client.get(f"/api/v1/papers/{paper.id}/chunks")
    assert resp.status_code == 200
    chunks = resp.json()
    assert len(chunks) == 2
    assert all("text" in c for c in chunks)


# ---------- 9. Detail 404 ----------


def test_get_paper_404(client):
    resp = client.get("/api/v1/papers/999")
    assert resp.status_code == 404


def test_get_chunks_404_when_paper_missing(client):
    resp = client.get("/api/v1/papers/999/chunks")
    assert resp.status_code == 404


# ---------- 10. Delete cascade ----------


def test_delete_paper_cascades_to_chunks_and_chunk_embeddings(
    client, db_session, tmp_paper
):
    paper = tmp_paper(n_chunks=3)
    chunk_ids = [c.id for c in paper.chunks]
    # Pre-seed chunk_embeddings rows so we can verify the trigger fires.
    vec = [0.01] * 1536
    for cid in chunk_ids:
        db_session.execute(
            text("INSERT INTO chunk_embeddings(chunk_id, embedding) VALUES (:c, :e)"),
            {"c": cid, "e": struct.pack(f"{len(vec)}f", *vec)},
        )
    db_session.commit()

    pre = db_session.execute(text("SELECT count(*) FROM chunk_embeddings")).scalar()
    assert pre == 3

    resp = client.delete(f"/api/v1/papers/{paper.id}")
    assert resp.status_code == 204

    # Paper, chunks, chunk_embeddings all gone.
    assert db_session.query(Paper).filter(Paper.id == paper.id).first() is None
    assert db_session.query(Chunk).filter(Chunk.paper_id == paper.id).count() == 0
    post = db_session.execute(text("SELECT count(*) FROM chunk_embeddings")).scalar()
    assert post == 0

    # Subsequent GET returns 404.
    assert client.get(f"/api/v1/papers/{paper.id}").status_code == 404


def test_delete_paper_404_when_missing(client):
    resp = client.delete("/api/v1/papers/9999")
    assert resp.status_code == 404


# ---------- Embedding failure surfaces as 'failed' status, not as a 500 ----------


def test_upload_pdf_embedding_failure_still_creates_paper(
    client, db_session, monkeypatch
):
    """When embedding fails mid-ingest, the Paper survives with status='failed'."""
    _patch_pdf_extraction(
        monkeypatch,
        (
            "Long paragraph A with enough characters to survive cleaning.\n\n"
            "Long paragraph B with enough characters to survive cleaning."
        ),
    )
    fake = MagicMock()
    fake.embed.side_effect = RuntimeError("OpenAI down")
    monkeypatch.setattr(
        "backend.services.paper_service.EmbeddingInterface",
        lambda **_kwargs: fake,
    )

    resp = client.post("/api/v1/papers/", files=_multipart_pdf("offline.pdf"))
    assert resp.status_code == 200  # graceful degradation — not a 5xx
    data = resp.json()
    assert data["embedding_status_summary"]["failed"] >= 1
    assert data["embedding_status_summary"]["ready"] == 0


def test_upload_empty_pdf_returns_400(client, monkeypatch):
    """A PDF with no extractable text returns 400, not 500."""
    monkeypatch.setattr(
        "modules.pdf_processor.PDFProcessor.extract_text_pdfminer",
        lambda self, path: "",
    )
    monkeypatch.setattr(
        "modules.pdf_processor.PDFProcessor.extract_text_pypdf",
        lambda self, path: "",
    )
    resp = client.post("/api/v1/papers/", files=_multipart_pdf("blank.pdf"))
    assert resp.status_code == 400


def test_multipart_without_file_returns_400(client):
    """Multipart POST without a `file` field returns 400."""
    resp = client.post(
        "/api/v1/papers/",
        files={"other": ("x.txt", b"hi", "text/plain")},
    )
    assert resp.status_code == 400


def test_invalid_json_body_returns_400(client):
    """Malformed JSON body returns 400."""
    resp = client.post(
        "/api/v1/papers/",
        content=b"{not json}",
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 400


def test_upload_alias_endpoint(client, db_session, monkeypatch):
    """POST /upload alias works the same as POST / multipart."""
    _patch_pdf_extraction(monkeypatch)
    _patch_embed_success(monkeypatch)
    resp = client.post("/api/v1/papers/upload", files=_multipart_pdf("a.pdf"))
    assert resp.status_code == 200
    assert resp.json()["source"] == "upload"


def test_upload_bib_via_alias(client, db_session):
    resp = client.post(
        "/api/v1/papers/upload",
        files={"file": ("refs.bib", BIB_TWO_ENTRIES, "text/x-bibtex")},
    )
    assert resp.status_code == 200
    assert db_session.query(Paper).filter(Paper.source == "bib").count() == 2


def test_upload_empty_bib_returns_400(client):
    resp = client.post(
        "/api/v1/papers/",
        files={"file": ("empty.bib", b"% just a comment\n", "text/x-bibtex")},
    )
    assert resp.status_code == 400


# ---------- R4: POST /papers/related ----------


def _seed_corpus_for_related(db_session, n_papers: int = 3) -> list[Paper]:
    """Build N papers with one ready chunk each. Returns the Paper rows."""
    papers: list[Paper] = []
    for i in range(n_papers):
        p = Paper(
            user_id=1,
            title=f"Paper {i}",
            authors=f"Author {i}",
            year=2020 + i,
            source="upload",
            file_path=f"/tmp/p{i}.pdf",
        )
        db_session.add(p)
        db_session.commit()
        db_session.refresh(p)

        c = Chunk(
            user_id=1,
            paper_id=p.id,
            chunk_index=0,
            text=f"This is the body of paper {i}, with some content about a topic.",
            page_start=1,
            page_end=1,
            token_count=20,
            embedding_model_version="text-embedding-3-small",
            embedding_status="ready",
        )
        db_session.add(c)
        db_session.commit()
        papers.append(p)
    return papers


def _seed_related_vectors(db_session, papers: list[Paper]) -> None:
    """Insert deterministic vectors so the related-query is solvable."""
    v = struct.pack(f"{1536}f", *([0.5 / (1536**0.5)] * 1536))
    for p in papers:
        for c in p.chunks:
            db_session.execute(
                text(
                    "INSERT INTO chunk_embeddings(chunk_id, embedding) "
                    "VALUES (:cid, :e)"
                ),
                {"cid": c.id, "e": v},
            )
    db_session.commit()


def _patch_related_embed(monkeypatch) -> None:
    """Stub EmbeddingInterface so the route's retrieval call doesn't hit OpenAI."""
    v = [0.5 / (1536**0.5)] * 1536
    fake = MagicMock()
    fake.embed.return_value = [v]
    monkeypatch.setattr(
        "backend.services.rag_service.EmbeddingInterface",
        lambda **_kwargs: fake,
    )


def test_related_happy_path_returns_papers(client, db_session, monkeypatch):
    papers = _seed_corpus_for_related(db_session, n_papers=3)
    _seed_related_vectors(db_session, papers)
    _patch_related_embed(monkeypatch)

    resp = client.post(
        "/api/v1/papers/related",
        json={"query": "some question about a topic", "top_k": 3},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "items" in body
    items = body["items"]
    assert len(items) == 3
    for item in items:
        assert "paper_id" in item
        assert "title" in item
        assert "score" in item
        assert "best_chunk_id" in item
        assert "snippet" in item


def test_related_empty_query_returns_422(client):
    resp = client.post("/api/v1/papers/related", json={"query": "   "})
    assert resp.status_code == 422


def test_related_top_k_out_of_range_returns_422(client):
    resp = client.post(
        "/api/v1/papers/related",
        json={"query": "ok", "top_k": 0},
    )
    assert resp.status_code == 422
    resp = client.post(
        "/api/v1/papers/related",
        json={"query": "ok", "top_k": 21},
    )
    assert resp.status_code == 422


def test_related_empty_corpus_returns_empty_items(client, monkeypatch):
    """No papers in the DB -> 200 with empty items list (not 404)."""
    _patch_related_embed(monkeypatch)
    resp = client.post("/api/v1/papers/related", json={"query": "anything"})
    assert resp.status_code == 200
    assert resp.json() == {"items": []}


def test_related_default_top_k_is_3(client, db_session, monkeypatch):
    """Body without `top_k` defaults to 3 papers."""
    papers = _seed_corpus_for_related(db_session, n_papers=5)
    _seed_related_vectors(db_session, papers)
    _patch_related_embed(monkeypatch)

    resp = client.post("/api/v1/papers/related", json={"query": "topic"})
    assert resp.status_code == 200
    assert len(resp.json()["items"]) == 3


def test_related_does_not_shadow_paper_detail_route(client, monkeypatch):
    """The `POST /related` route must be processed by the new endpoint,
    not accidentally captured by `GET /{paper_id}`'s int-parsing of
    the literal string "related". Route ordering (related registered
    BEFORE {paper_id}) is the guard that keeps this from regressing.

    Positive check: POST /related with a valid body returns 200, even
    on an empty corpus — proving the route is reached. A
    cross-method check (e.g. GET /related → 422) is unreliable here
    because FastAPI's `GET /{paper_id}` happily attempts to parse
    "related" as int and returns 422; the int-parse failure means
    GET-side shadowing IS expected behaviour for unknown GET subpaths.
    """
    _patch_related_embed(monkeypatch)
    resp = client.post(
        "/api/v1/papers/related",
        json={"query": "anything"},
    )
    # 200 confirms the dispatcher reached the new endpoint.
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"items": []}
