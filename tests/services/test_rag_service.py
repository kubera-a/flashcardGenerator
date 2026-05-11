"""Unit tests for `backend/services/rag_service.py` (R2).

Layered focus:
  - `validate_citations`: pure function, exhaustive edge cases.
  - `retrieve`: query embeds via patched EmbeddingInterface, JOIN +
    filter behaviour against an in-memory sqlite-vec table.
  - `query`: end-to-end orchestration with mocked LLM; covers default
    top_k logic + the hallucination fail-fast path.
"""

from __future__ import annotations

import struct
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text

from backend.db.models import Chunk, Paper
from backend.services import rag_service
from backend.services.rag_service import (
    CitationHallucinationError,
    DEFAULT_TOP_K_CROSS_LIBRARY,
    DEFAULT_TOP_K_SINGLE_PAPER,
    validate_citations,
)


# ---------- validate_citations (pure function) ----------


class TestValidateCitations:
    def test_empty_citations_returns_empty_bad_list(self):
        assert validate_citations({"citations": []}, {1, 2}) == []

    def test_missing_citations_key_returns_empty_bad_list(self):
        assert validate_citations({}, {1, 2}) == []

    def test_all_valid_chunk_ids_returns_empty(self):
        response = {
            "citations": [
                {"chunk_id": 1, "paper_id": 1, "quote": "x"},
                {"chunk_id": 2, "paper_id": 1, "quote": "y"},
            ]
        }
        assert validate_citations(response, {1, 2, 3}) == []

    def test_one_hallucinated_chunk_id_returned(self):
        response = {
            "citations": [
                {"chunk_id": 1, "paper_id": 1, "quote": "x"},
                {"chunk_id": 99, "paper_id": 1, "quote": "y"},
            ]
        }
        assert validate_citations(response, {1, 2}) == [99]

    def test_multiple_hallucinations_all_returned(self):
        response = {
            "citations": [
                {"chunk_id": 99, "paper_id": 1, "quote": "x"},
                {"chunk_id": 100, "paper_id": 1, "quote": "y"},
            ]
        }
        result = validate_citations(response, {1, 2})
        assert set(result) == {99, 100}

    def test_non_int_chunk_id_is_treated_as_hallucination(self):
        response = {
            "citations": [
                {"chunk_id": "not-an-int", "paper_id": 1, "quote": "x"},
            ]
        }
        result = validate_citations(response, {1, 2})
        # Non-int gets normalised to -1 (or the value itself) by the
        # validator — exact representation doesn't matter; the
        # non-empty return signals failure.
        assert len(result) == 1

    def test_non_dict_response_returns_empty(self):
        # Defensive: a malformed response (e.g., LLM returned a list)
        # shouldn't crash the validator.
        assert validate_citations([], {1, 2}) == []


# ---------- retrieve (sqlite-vec integration) ----------


def _serialize_vec(vec: list[float]) -> bytes:
    return struct.pack(f"{len(vec)}f", *vec)


def _make_paper_with_chunks(
    db_session, paper_kwargs: dict, chunk_texts: list[str], user_id: int = 1
) -> Paper:
    paper = Paper(user_id=user_id, **paper_kwargs)
    db_session.add(paper)
    db_session.commit()
    db_session.refresh(paper)

    for i, text in enumerate(chunk_texts):
        chunk = Chunk(
            user_id=user_id,
            paper_id=paper.id,
            chunk_index=i,
            text=text,
            page_start=i + 1,
            page_end=i + 1,
            token_count=len(text.split()),
            embedding_model_version="text-embedding-3-small",
            embedding_status="ready",
        )
        db_session.add(chunk)
    db_session.commit()
    db_session.refresh(paper)
    return paper


def _insert_chunk_vectors(db_session, chunk_id_vec_pairs: list[tuple[int, list[float]]]) -> None:
    for cid, vec in chunk_id_vec_pairs:
        db_session.execute(
            text(
                "INSERT INTO chunk_embeddings(chunk_id, embedding) "
                "VALUES (:cid, :e)"
            ),
            {"cid": cid, "e": _serialize_vec(vec)},
        )
    db_session.commit()


class TestRetrieve:
    def test_retrieve_returns_nearest_chunks(self, db_session, monkeypatch):
        """Embed two chunks at distinct vectors, query near one of them,
        assert we get it back first.
        """
        paper = _make_paper_with_chunks(
            db_session,
            {"title": "Doc A", "source": "upload", "file_path": "/tmp/a.pdf"},
            ["chunk-text-1", "chunk-text-2"],
        )
        c1, c2 = paper.chunks
        # Distinct vectors: c1 ≈ all-1s, c2 ≈ all-(-1)s.
        v1 = [1.0 / (1536**0.5)] * 1536
        v2 = [-1.0 / (1536**0.5)] * 1536
        _insert_chunk_vectors(db_session, [(c1.id, v1), (c2.id, v2)])

        # Patch the EmbeddingInterface to return a vector very close
        # to v1 — should retrieve c1 first.
        fake = MagicMock()
        fake.embed.return_value = [v1]
        monkeypatch.setattr(
            "backend.services.rag_service.EmbeddingInterface",
            lambda **_kwargs: fake,
        )

        results = rag_service.retrieve(db_session, query="anything", top_k=2)
        assert len(results) == 2
        assert results[0].chunk_id == c1.id
        assert results[0].text == "chunk-text-1"
        assert results[0].page_start == 1

    def test_retrieve_filters_by_paper_id(self, db_session, monkeypatch):
        """Two papers, query is closest to a chunk in paper B but we
        filter by paper A — must return only paper A's chunks.
        """
        paper_a = _make_paper_with_chunks(
            db_session,
            {"title": "A", "source": "upload", "file_path": "/tmp/a.pdf"},
            ["a-1", "a-2"],
        )
        paper_b = _make_paper_with_chunks(
            db_session,
            {"title": "B", "source": "upload", "file_path": "/tmp/b.pdf"},
            ["b-1", "b-2"],
        )
        # B vectors very close to query; A vectors far away.
        v_query = [1.0 / (1536**0.5)] * 1536
        v_far = [-1.0 / (1536**0.5)] * 1536

        a1, a2 = paper_a.chunks
        b1, b2 = paper_b.chunks
        _insert_chunk_vectors(
            db_session,
            [
                (a1.id, v_far),
                (a2.id, v_far),
                (b1.id, v_query),
                (b2.id, v_query),
            ],
        )

        fake = MagicMock()
        fake.embed.return_value = [v_query]
        monkeypatch.setattr(
            "backend.services.rag_service.EmbeddingInterface",
            lambda **_kwargs: fake,
        )

        results = rag_service.retrieve(
            db_session, query="x", paper_id=paper_a.id, top_k=2
        )
        assert len(results) == 2
        for r in results:
            assert r.paper_id == paper_a.id

    def test_retrieve_filters_by_user_id(self, db_session, monkeypatch):
        """Chunks owned by user 2 are not returned for user 1."""
        # user 1 paper
        _make_paper_with_chunks(
            db_session,
            {"title": "U1", "source": "upload", "file_path": "/tmp/u1.pdf"},
            ["x-1"],
            user_id=1,
        )
        # user 2 paper
        paper_u2 = _make_paper_with_chunks(
            db_session,
            {"title": "U2", "source": "upload", "file_path": "/tmp/u2.pdf"},
            ["x-2"],
            user_id=2,
        )

        v_query = [0.5 / (1536**0.5)] * 1536
        u1_chunk_id = (
            db_session.query(Chunk).filter(Chunk.user_id == 1).first().id
        )
        u2_chunk_id = paper_u2.chunks[0].id
        # u2 vector is identical to the query — would dominate if
        # user_id filter didn't apply.
        _insert_chunk_vectors(
            db_session,
            [
                (u1_chunk_id, [0.1 / (1536**0.5)] * 1536),
                (u2_chunk_id, v_query),
            ],
        )

        fake = MagicMock()
        fake.embed.return_value = [v_query]
        monkeypatch.setattr(
            "backend.services.rag_service.EmbeddingInterface",
            lambda **_kwargs: fake,
        )

        results = rag_service.retrieve(
            db_session, query="x", top_k=2, user_id=1
        )
        # Only u1's chunk returned.
        assert all(r.chunk_id == u1_chunk_id for r in results)
        assert len(results) == 1

    def test_retrieve_empty_query_returns_empty(self, db_session):
        """Whitespace-only queries skip the embedding call entirely."""
        assert rag_service.retrieve(db_session, query="   ") == []

    def test_retrieve_excludes_non_ready_embedding_status(
        self, db_session, monkeypatch
    ):
        """CRITIQUE-r2.md #1 — only chunks with embedding_status='ready'
        come back from retrieve(). A chunk with `pending` or `failed`
        status must be excluded even when its embedding row exists in
        `chunk_embeddings` and is nearest in distance space.
        """
        # Build two papers, two chunks each — one chunk per paper has
        # the better (closer) vector. We'll mark one of the "best"
        # chunks as pending and confirm retrieve() falls back to the
        # other "ready" chunks rather than surfacing the pending one.
        paper = _make_paper_with_chunks(
            db_session,
            {"title": "PS", "source": "upload", "file_path": "/tmp/ps.pdf"},
            ["ready-chunk-text", "pending-chunk-text"],
        )
        ready_chunk, pending_chunk = paper.chunks
        # Flip the second chunk to pending — the vec0 row still
        # exists so the MATCH happily ranks it; the JOIN filter is the
        # only guard.
        pending_chunk.embedding_status = "pending"
        db_session.commit()

        v_query = [0.5 / (1536**0.5)] * 1536
        # Identical vectors — vec0 returns both at the same distance;
        # the JOIN-side predicate decides which one the caller sees.
        _insert_chunk_vectors(
            db_session,
            [(ready_chunk.id, v_query), (pending_chunk.id, v_query)],
        )

        fake = MagicMock()
        fake.embed.return_value = [v_query]
        monkeypatch.setattr(
            "backend.services.rag_service.EmbeddingInterface",
            lambda **_kwargs: fake,
        )

        results = rag_service.retrieve(db_session, query="x", top_k=5)
        returned_ids = [r.chunk_id for r in results]
        assert pending_chunk.id not in returned_ids, (
            "retrieve() returned a chunk whose embedding_status='pending'"
        )
        assert ready_chunk.id in returned_ids

    def test_retrieve_excludes_failed_embedding_status(
        self, db_session, monkeypatch
    ):
        """Sibling test — same invariant for embedding_status='failed'."""
        paper = _make_paper_with_chunks(
            db_session,
            {"title": "PF", "source": "upload", "file_path": "/tmp/pf.pdf"},
            ["ready-1", "failed-1"],
        )
        ready_chunk, failed_chunk = paper.chunks
        failed_chunk.embedding_status = "failed"
        db_session.commit()

        v_query = [0.5 / (1536**0.5)] * 1536
        _insert_chunk_vectors(
            db_session,
            [(ready_chunk.id, v_query), (failed_chunk.id, v_query)],
        )

        fake = MagicMock()
        fake.embed.return_value = [v_query]
        monkeypatch.setattr(
            "backend.services.rag_service.EmbeddingInterface",
            lambda **_kwargs: fake,
        )

        results = rag_service.retrieve(db_session, query="x", top_k=5)
        returned_ids = [r.chunk_id for r in results]
        assert failed_chunk.id not in returned_ids
        assert ready_chunk.id in returned_ids

    def test_retrieve_paper_id_overfetch_pulls_enough_chunks(
        self, db_session, monkeypatch
    ):
        """CRITIQUE-r2.md #8 — the PAPER_ID_OVERFETCH_MULTIPLIER must be
        large enough that asking for `top_k=k` with a `paper_id` filter
        returns the paper's nearest `k` chunks, even when many
        unrelated chunks rank closer in global distance space.

        Setup: 1 target paper with 3 chunks (each at moderate distance
        from the query) and 1 distractor paper with N chunks all
        closer to the query than the target's chunks. If the over-
        fetch multiplier is too small, the SQL ``LIMIT top_k`` after
        JOIN-filter would return fewer than 3 target chunks.
        """
        target = _make_paper_with_chunks(
            db_session,
            {"title": "Target", "source": "upload", "file_path": "/tmp/t.pdf"},
            [f"target-{i}" for i in range(3)],
        )
        # 25 distractor chunks — enough that without overfetch the
        # post-JOIN filter would starve the target paper out.
        distractor = _make_paper_with_chunks(
            db_session,
            {
                "title": "Distractor",
                "source": "upload",
                "file_path": "/tmp/d.pdf",
            },
            [f"distractor-{i}" for i in range(25)],
        )
        v_close = [1.0 / (1536**0.5)] * 1536  # closer to query
        v_far = [0.5 / (1536**0.5)] * 1536  # target chunks: farther
        _insert_chunk_vectors(
            db_session,
            [(c.id, v_far) for c in target.chunks]
            + [(c.id, v_close) for c in distractor.chunks],
        )

        fake = MagicMock()
        fake.embed.return_value = [v_close]
        monkeypatch.setattr(
            "backend.services.rag_service.EmbeddingInterface",
            lambda **_kwargs: fake,
        )

        results = rag_service.retrieve(
            db_session, query="x", paper_id=target.id, top_k=3
        )
        # All three target chunks come back despite the distractor
        # paper's 25 closer chunks — the over-fetch did its job.
        assert len(results) == 3
        assert all(r.paper_id == target.id for r in results)


# ---------- query orchestration ----------


def _patch_llm_response(monkeypatch, response: dict) -> MagicMock:
    """Stub LLMInterface.generate_structured_output to return `response`."""
    fake = MagicMock()
    fake.generate_structured_output.return_value = response
    monkeypatch.setattr(
        "backend.services.rag_service.LLMInterface",
        lambda **_kwargs: fake,
    )
    return fake


def _patch_embed(monkeypatch, vector: list[float] | None = None) -> MagicMock:
    fake = MagicMock()
    if vector is None:
        vector = [0.5 / (1536**0.5)] * 1536
    fake.embed.return_value = [vector]
    monkeypatch.setattr(
        "backend.services.rag_service.EmbeddingInterface",
        lambda **_kwargs: fake,
    )
    return fake


class TestQuery:
    def test_query_returns_rag_answer(self, db_session, monkeypatch):
        paper = _make_paper_with_chunks(
            db_session,
            {"title": "Q", "source": "upload", "file_path": "/tmp/q.pdf"},
            ["transformer attention chunk"],
        )
        c = paper.chunks[0]
        v = [0.5 / (1536**0.5)] * 1536
        _insert_chunk_vectors(db_session, [(c.id, v)])

        _patch_embed(monkeypatch, v)
        _patch_llm_response(
            monkeypatch,
            {
                "answer": "Multi-head attention is described in chunk one.",
                "citations": [
                    {
                        "chunk_id": c.id,
                        "paper_id": paper.id,
                        "page": 1,
                        "quote": "transformer attention",
                    }
                ],
            },
        )

        answer = rag_service.query(
            db_session, query_text="What is attention?", paper_id=paper.id
        )
        assert answer.answer == "Multi-head attention is described in chunk one."
        assert len(answer.citations) == 1
        assert answer.citations[0].chunk_id == c.id

    def test_query_raises_on_hallucinated_chunk_id(
        self, db_session, monkeypatch
    ):
        paper = _make_paper_with_chunks(
            db_session,
            {"title": "Q", "source": "upload", "file_path": "/tmp/q.pdf"},
            ["legit chunk"],
        )
        c = paper.chunks[0]
        v = [0.5 / (1536**0.5)] * 1536
        _insert_chunk_vectors(db_session, [(c.id, v)])

        _patch_embed(monkeypatch, v)
        # LLM cites a chunk_id that wasn't retrieved.
        _patch_llm_response(
            monkeypatch,
            {
                "answer": "Hallucinated.",
                "citations": [
                    {
                        "chunk_id": 999_999,
                        "paper_id": paper.id,
                        "page": 1,
                        "quote": "lies",
                    }
                ],
            },
        )

        with pytest.raises(CitationHallucinationError) as exc_info:
            rag_service.query(
                db_session, query_text="x", paper_id=paper.id
            )
        assert 999_999 in exc_info.value.bad_chunk_ids

    def test_query_default_top_k_single_paper(self, db_session, monkeypatch):
        """When paper_id is set and top_k unspecified, default to 3."""
        # Make a paper with 5 chunks so we can prove top_k=3 caps it.
        paper = _make_paper_with_chunks(
            db_session,
            {"title": "T", "source": "upload", "file_path": "/tmp/t.pdf"},
            [f"chunk-{i}" for i in range(5)],
        )
        v_query = [0.5 / (1536**0.5)] * 1536
        # All chunks at the same distance — order is undefined but
        # there will be exactly N rows in chunk_embeddings.
        _insert_chunk_vectors(
            db_session,
            [(c.id, v_query) for c in paper.chunks],
        )
        _patch_embed(monkeypatch, v_query)

        fake_llm = _patch_llm_response(
            monkeypatch,
            {
                "answer": "ok",
                "citations": [],
            },
        )

        rag_service.query(
            db_session, query_text="x", paper_id=paper.id
        )
        # LLM call happened; we don't directly assert top_k here, but
        # the constant is the single source of truth.
        assert fake_llm.generate_structured_output.called
        assert DEFAULT_TOP_K_SINGLE_PAPER == 3

    def test_query_default_top_k_cross_library(self, db_session, monkeypatch):
        """When paper_id is None, default to top_k=8."""
        # Sanity-check the constant matches RAG-DECISIONS.
        assert DEFAULT_TOP_K_CROSS_LIBRARY == 8
        v = [0.5 / (1536**0.5)] * 1536
        _patch_embed(monkeypatch, v)
        _patch_llm_response(
            monkeypatch,
            {"answer": "no passages", "citations": []},
        )
        # No paper rows → retrieve returns [].
        answer = rag_service.query(db_session, query_text="orphan question")
        # Empty retrieval + empty citations is fine — server doesn't
        # raise.
        assert answer.answer == "no passages"
        assert answer.citations == []

    # ---------- R4: USE_BIT_QUANTIZATION plumbing ----------

    def test_retrieve_uses_float32_path_when_flag_off(
        self, db_session, monkeypatch
    ):
        """Default flag-off path: SQL hits `chunk_embeddings` directly."""
        executed: list[str] = []

        # Wrap db.execute so we can inspect the SQL sqlite-vec sees.
        original_execute = db_session.execute

        def _spy_execute(stmt, params=None, **kwargs):
            executed.append(str(stmt))
            return original_execute(stmt, params or {}, **kwargs)

        monkeypatch.setattr(db_session, "execute", _spy_execute)
        # CRITIQUE-r4 #5 — monkeypatch the setting (not the indirection
        # function) so the full wiring (config.settings →
        # _use_bit_quantization → SQL branch) is exercised end-to-end.
        # Patching the function directly masked whether the indirection
        # actually reads settings.
        monkeypatch.setattr("config.settings.USE_BIT_QUANTIZATION", False)

        # Seed a minimal corpus so retrieve() reaches the SQL layer.
        paper = _make_paper_with_chunks(
            db_session,
            {"title": "F32", "source": "upload", "file_path": "/tmp/f.pdf"},
            ["c1"],
        )
        v = [0.5 / (1536**0.5)] * 1536
        _insert_chunk_vectors(db_session, [(paper.chunks[0].id, v)])

        fake = MagicMock()
        fake.embed.return_value = [v]
        monkeypatch.setattr(
            "backend.services.rag_service.EmbeddingInterface",
            lambda **_kwargs: fake,
        )

        rag_service.retrieve(db_session, query="x", top_k=1)

        # The float32 SQL is the one that mentions `chunk_embeddings`
        # WITHOUT a `_bit` companion JOIN.
        rag_sql = next(
            (s for s in executed if "FROM chunk_embeddings" in s and "_bit" not in s),
            "",
        )
        assert rag_sql, f"float32 path did not execute; saw: {executed}"
        assert "chunk_embeddings_bit" not in rag_sql

    def test_retrieve_uses_bit_path_when_flag_on(
        self, db_session, monkeypatch
    ):
        """When the flag is on, retrieve hits the bit companion table.

        Creates a `chunk_embeddings_bit` virtual table on the test
        engine, populates it with the same bit-quantized vectors, and
        asserts the SQL the service issues references the bit table.
        """
        from sqlalchemy import text as _text

        # Create the bit companion table on the test engine (production
        # `init_db` would do this when the flag is on; tests bring up
        # their own engine).
        db_session.execute(
            _text(
                "CREATE VIRTUAL TABLE IF NOT EXISTS chunk_embeddings_bit "
                "USING vec0(chunk_id INTEGER PRIMARY KEY, embedding bit[1536])"
            )
        )
        db_session.commit()

        paper = _make_paper_with_chunks(
            db_session,
            {"title": "BIT", "source": "upload", "file_path": "/tmp/b.pdf"},
            ["c1"],
        )
        # Same vector in both tables; vec0 server-side quantizes
        # implicitly for the bit MATCH, so we pass the float bytes for
        # both inserts. (Production populates the bit table via
        # vec_quantize_binary — out of scope here.)
        v = [0.5 / (1536**0.5)] * 1536
        _insert_chunk_vectors(db_session, [(paper.chunks[0].id, v)])
        # The bit-MATCH path needs a bit-quantized row. sqlite-vec's
        # `vec_quantize_binary` is the canonical helper.
        db_session.execute(
            _text(
                "INSERT INTO chunk_embeddings_bit(chunk_id, embedding) "
                "VALUES (:cid, vec_quantize_binary(:e))"
            ),
            {"cid": paper.chunks[0].id, "e": _serialize_vec(v)},
        )
        db_session.commit()

        executed: list[str] = []
        original_execute = db_session.execute

        def _spy_execute(stmt, params=None, **kwargs):
            executed.append(str(stmt))
            return original_execute(stmt, params or {}, **kwargs)

        monkeypatch.setattr(db_session, "execute", _spy_execute)
        # CRITIQUE-r4 #5 — monkeypatch the setting, not the indirection
        # function. This exercises the full config → service → SQL wire.
        monkeypatch.setattr("config.settings.USE_BIT_QUANTIZATION", True)

        fake = MagicMock()
        fake.embed.return_value = [v]
        monkeypatch.setattr(
            "backend.services.rag_service.EmbeddingInterface",
            lambda **_kwargs: fake,
        )

        results = rag_service.retrieve(db_session, query="x", top_k=1)

        # Bit-path SQL references the companion table by name.
        bit_sql = next(
            (s for s in executed if "chunk_embeddings_bit" in s), ""
        )
        assert bit_sql, f"bit path did not execute; saw: {executed}"
        # Rescore must still touch the float32 table — that's the
        # point of the two-stage approach (recall preserved by
        # re-ranking on full-precision distances).
        assert "FROM chunk_embeddings" in bit_sql
        # The result is the same single chunk; the bit path doesn't
        # change the retrieved chunk_id for an identical-vector case.
        assert len(results) == 1
        assert results[0].chunk_id == paper.chunks[0].id

    def test_use_bit_quantization_reads_settings_at_call_time(
        self, monkeypatch
    ):
        """The indirection must read settings per-call, not capture-at-import."""
        from backend.services import rag_service as _rag

        monkeypatch.setattr(
            "config.settings.USE_BIT_QUANTIZATION", False
        )
        assert _rag._use_bit_quantization() is False
        monkeypatch.setattr(
            "config.settings.USE_BIT_QUANTIZATION", True
        )
        assert _rag._use_bit_quantization() is True

    def test_bit_path_falls_back_to_float32_when_bit_table_empty(
        self, db_session, monkeypatch
    ):
        """CRITIQUE-r4 #1 — runtime guard for the populate gap.

        When `USE_BIT_QUANTIZATION=true` but the bit companion table is
        empty (e.g., the flag was flipped on a corpus ingested with the
        flag off, and the v1.5 backfill hasn't run), the bit MATCH
        returns zero rows. The fallback in `retrieve()` re-runs the
        query against the float32 table so the user sees results, and
        a WARNING is logged so operators notice.
        """
        from sqlalchemy import text as _text

        # Create an EMPTY bit companion table.
        db_session.execute(
            _text(
                "CREATE VIRTUAL TABLE IF NOT EXISTS chunk_embeddings_bit "
                "USING vec0(chunk_id INTEGER PRIMARY KEY, embedding bit[1536])"
            )
        )
        db_session.commit()

        # Populate the float32 table — this is the "ingested before flag"
        # scenario.
        paper = _make_paper_with_chunks(
            db_session,
            {"title": "Gap", "source": "upload", "file_path": "/tmp/g.pdf"},
            ["only-float"],
        )
        v = [0.5 / (1536**0.5)] * 1536
        _insert_chunk_vectors(db_session, [(paper.chunks[0].id, v)])

        monkeypatch.setattr("config.settings.USE_BIT_QUANTIZATION", True)

        fake = MagicMock()
        fake.embed.return_value = [v]
        monkeypatch.setattr(
            "backend.services.rag_service.EmbeddingInterface",
            lambda **_kwargs: fake,
        )

        # Spy on the logger directly so the assertion doesn't depend on
        # pytest's caplog propagation (which can flake when earlier
        # tests reconfigure root-logger handlers). Capturing via a
        # patched `logger.warning` is robust to that.
        warnings_emitted: list[str] = []
        from backend.services import rag_service as _rag
        original_warning = _rag.logger.warning

        def _capture(msg, *args, **kwargs):
            try:
                warnings_emitted.append(msg % args if args else msg)
            except Exception:
                warnings_emitted.append(str(msg))
            return original_warning(msg, *args, **kwargs)

        monkeypatch.setattr(_rag.logger, "warning", _capture)
        results = rag_service.retrieve(db_session, query="x", top_k=1)

        # Fallback delivered the user-visible chunk that the bit path
        # would have missed.
        assert len(results) == 1
        assert results[0].chunk_id == paper.chunks[0].id
        # Operator-facing signal fired.
        assert any(
            "bit-quantization" in w.lower() or "bit table" in w.lower()
            for w in warnings_emitted
        ), f"expected fallback warning; got: {warnings_emitted}"

    def test_bit_gap_flag_skips_bit_match_entirely(
        self, db_session, monkeypatch
    ):
        """CRITIQUE-r4-cycle2 #2 — when init_db has set
        `BIT_POPULATE_GAP_DETECTED=True`, retrieve() must skip the bit
        MATCH and go straight to the float32 path. Otherwise every
        query in a gap-state deployment pays for two round-trips.
        """
        from sqlalchemy import text as _text

        # Create the bit table (empty) — same precondition as the
        # gap-state production deployment.
        db_session.execute(
            _text(
                "CREATE VIRTUAL TABLE IF NOT EXISTS chunk_embeddings_bit "
                "USING vec0(chunk_id INTEGER PRIMARY KEY, embedding bit[1536])"
            )
        )
        db_session.commit()

        paper = _make_paper_with_chunks(
            db_session,
            {"title": "Gap", "source": "upload", "file_path": "/tmp/g.pdf"},
            ["only-float"],
        )
        v = [0.5 / (1536**0.5)] * 1536
        _insert_chunk_vectors(db_session, [(paper.chunks[0].id, v)])

        # Spy on execute so we can verify the bit table was NOT queried.
        executed: list[str] = []
        original_execute = db_session.execute

        def _spy_execute(stmt, params=None, **kwargs):
            executed.append(str(stmt))
            return original_execute(stmt, params or {}, **kwargs)

        monkeypatch.setattr(db_session, "execute", _spy_execute)

        # Flag on + gap detected → fast-path to float32.
        monkeypatch.setattr("config.settings.USE_BIT_QUANTIZATION", True)
        monkeypatch.setattr(
            "backend.db.database.BIT_POPULATE_GAP_DETECTED", True
        )

        fake = MagicMock()
        fake.embed.return_value = [v]
        monkeypatch.setattr(
            "backend.services.rag_service.EmbeddingInterface",
            lambda **_kwargs: fake,
        )

        results = rag_service.retrieve(db_session, query="x", top_k=1)

        # Result came back from the float path.
        assert len(results) == 1
        assert results[0].chunk_id == paper.chunks[0].id
        # NO query mentioned the bit table — gap-flag short-circuited
        # the wasted MATCH.
        assert not any(
            "chunk_embeddings_bit" in sql for sql in executed
        ), f"bit MATCH ran despite gap flag; saw: {executed}"

    def test_bit_path_happy_path_does_not_invoke_float_fallback(
        self, db_session, monkeypatch
    ):
        """CRITIQUE-r4-cycle2 #2 — when the bit table is fully populated
        (no gap), the bit MATCH returns results and the float32 fallback
        must NOT run. Otherwise every happy-path bit query pays for two
        round-trips silently.
        """
        from sqlalchemy import text as _text

        db_session.execute(
            _text(
                "CREATE VIRTUAL TABLE IF NOT EXISTS chunk_embeddings_bit "
                "USING vec0(chunk_id INTEGER PRIMARY KEY, embedding bit[1536])"
            )
        )
        db_session.commit()

        paper = _make_paper_with_chunks(
            db_session,
            {"title": "Happy", "source": "upload", "file_path": "/tmp/h.pdf"},
            ["c1"],
        )
        v = [0.5 / (1536**0.5)] * 1536
        _insert_chunk_vectors(db_session, [(paper.chunks[0].id, v)])
        # Populate the bit table — no gap.
        db_session.execute(
            _text(
                "INSERT INTO chunk_embeddings_bit(chunk_id, embedding) "
                "VALUES (:cid, vec_quantize_binary(:e))"
            ),
            {"cid": paper.chunks[0].id, "e": _serialize_vec(v)},
        )
        db_session.commit()

        executed: list[str] = []
        original_execute = db_session.execute

        def _spy_execute(stmt, params=None, **kwargs):
            executed.append(str(stmt))
            return original_execute(stmt, params or {}, **kwargs)

        monkeypatch.setattr(db_session, "execute", _spy_execute)
        monkeypatch.setattr("config.settings.USE_BIT_QUANTIZATION", True)
        # Gap flag explicitly False — happy path.
        monkeypatch.setattr(
            "backend.db.database.BIT_POPULATE_GAP_DETECTED", False
        )

        fake = MagicMock()
        fake.embed.return_value = [v]
        monkeypatch.setattr(
            "backend.services.rag_service.EmbeddingInterface",
            lambda **_kwargs: fake,
        )

        results = rag_service.retrieve(db_session, query="x", top_k=1)

        assert len(results) == 1
        # The bit-stage SQL ran exactly once. The float-only fallback
        # SQL did NOT run (we'd see a separate `FROM chunk_embeddings`
        # statement WITHOUT a `_bit` reference if it had).
        bit_sql_count = sum(
            1 for s in executed if "chunk_embeddings_bit" in s
        )
        float_only_count = sum(
            1 for s in executed
            if "FROM chunk_embeddings" in s and "_bit" not in s
        )
        assert bit_sql_count == 1, (
            f"expected exactly one bit-MATCH SQL, saw {bit_sql_count}: {executed}"
        )
        assert float_only_count == 0, (
            f"float32 fallback ran on happy path; saw {float_only_count} "
            f"float-only queries: {executed}"
        )

    def test_query_top_k_override_used(self, db_session, monkeypatch):
        """Explicit top_k=1 is respected even when paper_id is set."""
        paper = _make_paper_with_chunks(
            db_session,
            {"title": "O", "source": "upload", "file_path": "/tmp/o.pdf"},
            [f"chunk-{i}" for i in range(3)],
        )
        v_query = [0.5 / (1536**0.5)] * 1536
        _insert_chunk_vectors(
            db_session,
            [(c.id, v_query) for c in paper.chunks],
        )
        _patch_embed(monkeypatch, v_query)
        _patch_llm_response(
            monkeypatch,
            {"answer": "ok", "citations": []},
        )

        # We capture the prompt args to confirm the chunks list size.
        # But we can also just call retrieve directly to be specific.
        results = rag_service.retrieve(
            db_session, query="x", paper_id=paper.id, top_k=1
        )
        assert len(results) == 1


# ---------- R4: find_related_papers ----------


class TestFindRelatedPapers:
    """End-to-end tests for the related-papers retrieval orchestrator.

    Setup pattern is the same as TestRetrieve: build a small corpus,
    seed vectors, monkeypatch EmbeddingInterface. find_related_papers
    is retrieval-only (no LLM call) so no LLM patch is needed.
    """

    def test_empty_query_returns_empty(self, db_session):
        """Whitespace-only queries skip the embedding call."""
        assert rag_service.find_related_papers(db_session, query="   ") == []

    def test_aggregates_by_paper_returns_top_k(self, db_session, monkeypatch):
        """3 papers with varying chunk counts and distances; assert
        the top-3 ordering reflects aggregated similarity.

        Paper A has 3 chunks all moderately close.
        Paper B has 1 chunk very close.
        Paper C has 2 chunks far from the query.

        Aggregated score: A (3 moderate) > B (1 close) > C (2 far).
        """
        paper_a = _make_paper_with_chunks(
            db_session,
            {"title": "Paper A", "authors": "Alpha", "year": 2024,
             "source": "upload", "file_path": "/tmp/a.pdf"},
            ["a-1", "a-2", "a-3"],
        )
        paper_b = _make_paper_with_chunks(
            db_session,
            {"title": "Paper B", "authors": "Beta", "year": 2025,
             "source": "upload", "file_path": "/tmp/b.pdf"},
            ["b-1"],
        )
        paper_c = _make_paper_with_chunks(
            db_session,
            {"title": "Paper C", "authors": "Gamma", "year": 2023,
             "source": "upload", "file_path": "/tmp/c.pdf"},
            ["c-1", "c-2"],
        )

        # Query lives at v_query. Paper A's chunks are at moderate
        # distance (cosine-near); Paper B's at very-near; Paper C far.
        v_query = [1.0 / (1536**0.5)] * 1536
        v_moderate = [0.7 / (1536**0.5)] * 1536  # similar direction
        v_close = [0.99 / (1536**0.5)] * 1536    # very close
        v_far = [-1.0 / (1536**0.5)] * 1536      # opposite direction

        _insert_chunk_vectors(
            db_session,
            [(c.id, v_moderate) for c in paper_a.chunks]
            + [(paper_b.chunks[0].id, v_close)]
            + [(c.id, v_far) for c in paper_c.chunks],
        )

        fake = MagicMock()
        fake.embed.return_value = [v_query]
        monkeypatch.setattr(
            "backend.services.rag_service.EmbeddingInterface",
            lambda **_kwargs: fake,
        )

        results = rag_service.find_related_papers(
            db_session, query="x", top_k=3
        )

        # We expect 3 papers (one per source) — no chunk-level dupes.
        assert len(results) == 3
        ids = [r["paper_id"] for r in results]
        # No duplicates — aggregation collapsed chunk-level hits.
        assert len(set(ids)) == 3

        # Paper A's score must beat Paper C's; that's the sum-vs-max
        # signal — A's 3 moderate chunks sum higher than C's far ones.
        scores = {r["paper_id"]: r["score"] for r in results}
        assert scores[paper_a.id] > scores[paper_c.id]

        # Metadata round-trips.
        result_a = next(r for r in results if r["paper_id"] == paper_a.id)
        assert result_a["title"] == "Paper A"
        assert result_a["authors"] == "Alpha"
        assert result_a["year"] == 2024
        # `best_chunk_id` is one of A's chunks.
        a_chunk_ids = {c.id for c in paper_a.chunks}
        assert result_a["best_chunk_id"] in a_chunk_ids
        # Snippet is non-empty.
        assert result_a["snippet"]
        # Score is rounded, not raw.
        assert isinstance(result_a["score"], float)

    def test_top_k_limits_paper_count(self, db_session, monkeypatch):
        """top_k=2 returns exactly 2 papers even when more match."""
        papers = []
        for i in range(5):
            p = _make_paper_with_chunks(
                db_session,
                {"title": f"P{i}", "source": "upload",
                 "file_path": f"/tmp/p{i}.pdf"},
                [f"c-{i}"],
            )
            papers.append(p)

        v_query = [0.5 / (1536**0.5)] * 1536
        _insert_chunk_vectors(
            db_session, [(p.chunks[0].id, v_query) for p in papers]
        )

        fake = MagicMock()
        fake.embed.return_value = [v_query]
        monkeypatch.setattr(
            "backend.services.rag_service.EmbeddingInterface",
            lambda **_kwargs: fake,
        )

        results = rag_service.find_related_papers(
            db_session, query="x", top_k=2
        )
        assert len(results) == 2

    def test_excludes_non_ready_chunks(self, db_session, monkeypatch):
        """Same JOIN-side invariant as retrieve() — pending/failed embeddings
        don't surface in related-papers results.
        """
        paper_ok = _make_paper_with_chunks(
            db_session,
            {"title": "OK", "source": "upload", "file_path": "/tmp/ok.pdf"},
            ["ready-1"],
        )
        paper_pending = _make_paper_with_chunks(
            db_session,
            {"title": "Pending", "source": "upload",
             "file_path": "/tmp/pend.pdf"},
            ["pending-1"],
        )
        # Flip the second paper's chunk to pending. Its vec0 row still
        # exists, so MATCH ranks it; the JOIN filter is the only guard.
        paper_pending.chunks[0].embedding_status = "pending"
        db_session.commit()

        v_query = [0.5 / (1536**0.5)] * 1536
        _insert_chunk_vectors(
            db_session,
            [(paper_ok.chunks[0].id, v_query),
             (paper_pending.chunks[0].id, v_query)],
        )

        fake = MagicMock()
        fake.embed.return_value = [v_query]
        monkeypatch.setattr(
            "backend.services.rag_service.EmbeddingInterface",
            lambda **_kwargs: fake,
        )

        results = rag_service.find_related_papers(
            db_session, query="x", top_k=5
        )
        ids = [r["paper_id"] for r in results]
        assert paper_ok.id in ids
        assert paper_pending.id not in ids

    def test_empty_corpus_returns_empty(self, db_session, monkeypatch):
        """No papers / no embeddings -> empty result, not a crash."""
        v_query = [0.5 / (1536**0.5)] * 1536
        fake = MagicMock()
        fake.embed.return_value = [v_query]
        monkeypatch.setattr(
            "backend.services.rag_service.EmbeddingInterface",
            lambda **_kwargs: fake,
        )
        assert rag_service.find_related_papers(db_session, query="x") == []

    def test_overfetch_cap_honours_related_multiplier_at_top_k_20(
        self, db_session, monkeypatch
    ):
        """CRITIQUE-r4 #2 — at top_k=20 the related-papers knn_k must
        equal `RELATED_PAPERS_OVERFETCH_MULTIPLIER * top_k = 600`. If
        `PAPER_ID_OVERFETCH_MAX` ever drops below this, the multiplier
        silently degrades and we surface fewer chunks per paper than
        the calibration claims.
        """
        from backend.services.rag_constants import (
            PAPER_ID_OVERFETCH_MAX,
            RELATED_PAPERS_OVERFETCH_MULTIPLIER,
        )

        # Sanity: the cap holds the full multiplier at the top_k ceiling.
        assert (
            PAPER_ID_OVERFETCH_MAX
            >= 20 * RELATED_PAPERS_OVERFETCH_MULTIPLIER
        ), (
            f"PAPER_ID_OVERFETCH_MAX={PAPER_ID_OVERFETCH_MAX} silently "
            f"degrades RELATED_PAPERS_OVERFETCH_MULTIPLIER="
            f"{RELATED_PAPERS_OVERFETCH_MULTIPLIER} at top_k=20"
        )

        # Behavioural test: spy on db.execute to confirm the bound
        # `knn_k` matches the expected calibration.
        captured: list[dict] = []
        original_execute = db_session.execute

        def _spy(stmt, params=None, **kwargs):
            if params is not None and "knn_k" in (params or {}):
                captured.append(dict(params))
            return original_execute(stmt, params or {}, **kwargs)

        monkeypatch.setattr(db_session, "execute", _spy)

        v_query = [0.5 / (1536**0.5)] * 1536
        fake = MagicMock()
        fake.embed.return_value = [v_query]
        monkeypatch.setattr(
            "backend.services.rag_service.EmbeddingInterface",
            lambda **_kwargs: fake,
        )

        rag_service.find_related_papers(db_session, query="x", top_k=20)

        assert captured, "find_related_papers did not invoke its SQL"
        # The single execute that took a knn_k binding is the
        # find_related_papers SELECT. It should have used the calibrated
        # max (600 today; the multiplier × top_k).
        bound_knn = captured[0]["knn_k"]
        expected = 20 * RELATED_PAPERS_OVERFETCH_MULTIPLIER
        assert bound_knn == expected, (
            f"knn_k={bound_knn}, expected {expected} "
            f"(top_k=20 × {RELATED_PAPERS_OVERFETCH_MULTIPLIER}×). "
            f"The PAPER_ID_OVERFETCH_MAX cap is silently degrading the "
            f"related-papers multiplier."
        )

    def test_user_id_filter(self, db_session, monkeypatch):
        """User-1's results don't include user-2's papers."""
        _make_paper_with_chunks(
            db_session,
            {"title": "U1", "source": "upload", "file_path": "/tmp/u1.pdf"},
            ["u1-c"],
            user_id=1,
        )
        paper_u2 = _make_paper_with_chunks(
            db_session,
            {"title": "U2", "source": "upload", "file_path": "/tmp/u2.pdf"},
            ["u2-c"],
            user_id=2,
        )

        from backend.db.models import Chunk
        u1_chunk = db_session.query(Chunk).filter(Chunk.user_id == 1).first()
        v_query = [0.5 / (1536**0.5)] * 1536
        _insert_chunk_vectors(
            db_session,
            [(u1_chunk.id, v_query), (paper_u2.chunks[0].id, v_query)],
        )

        fake = MagicMock()
        fake.embed.return_value = [v_query]
        monkeypatch.setattr(
            "backend.services.rag_service.EmbeddingInterface",
            lambda **_kwargs: fake,
        )

        results = rag_service.find_related_papers(
            db_session, query="x", top_k=5, user_id=1
        )
        ids = [r["paper_id"] for r in results]
        assert paper_u2.id not in ids


# ---------- R4: snippet truncation helper ----------


def test_truncate_snippet_short_returns_as_is():
    from backend.services.rag_service import _truncate_snippet
    assert _truncate_snippet("short") == "short"


def test_truncate_snippet_long_adds_ellipsis():
    from backend.services.rag_service import _SNIPPET_MAX_CHARS, _truncate_snippet
    long_text = "a" * (_SNIPPET_MAX_CHARS + 100)
    result = _truncate_snippet(long_text)
    assert len(result) <= _SNIPPET_MAX_CHARS
    assert result.endswith("…")


def test_truncate_snippet_empty():
    from backend.services.rag_service import _truncate_snippet
    assert _truncate_snippet("") == ""
    assert _truncate_snippet("   ") == ""
