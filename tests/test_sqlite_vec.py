"""
Smoke test for the `sqlite-vec` extension wiring.

Proves the extension loads on the test engine and a trivial flat-KNN
query against a `vec0` virtual table works end-to-end. Uses a 4-dim
embedding to keep the test fixture small and obvious; the production
schema uses 1536 dims (see `RAG-DECISIONS.md` §3).

Hardware-specific p50/p95 numbers are not asserted here — that's
`scripts/bench_sqlite_vec.py`'s job (RAG-DECISIONS §9 open question #1).
"""

from __future__ import annotations

import struct

import pytest
from sqlalchemy import text


def _serialize_vec(vec: list[float]) -> bytes:
    """sqlite-vec accepts float vectors as packed-float bytes."""
    return struct.pack(f"{len(vec)}f", *vec)


def test_vec_version_available(sqlite_vec_engine):
    """The extension reports a version string when loaded."""
    with sqlite_vec_engine.connect() as conn:
        version = conn.execute(text("SELECT vec_version()")).scalar()
    assert version is not None
    assert version.startswith("v")


def test_flat_knn_top_1_matches_seed(sqlite_vec_engine):
    """Insert 10 vectors, query nearest to one of them, assert top-1 is exact match."""
    with sqlite_vec_engine.connect() as conn:
        conn.execute(
            text(
                "CREATE VIRTUAL TABLE smoke_vecs USING vec0("
                "chunk_id INTEGER PRIMARY KEY, embedding float[4])"
            )
        )

        # 10 vectors, the i-th vector being [i, 0, 0, 0] — distinct enough that
        # nearest-neighbour to vector i is itself with zero distance.
        for i in range(10):
            vec = [float(i), 0.0, 0.0, 0.0]
            conn.execute(
                text("INSERT INTO smoke_vecs(chunk_id, embedding) VALUES (:cid, :emb)"),
                {"cid": i, "emb": _serialize_vec(vec)},
            )
        conn.commit()

        # Query vec for i=5; nearest should be chunk_id=5 with distance ~0.
        query = _serialize_vec([5.0, 0.0, 0.0, 0.0])
        rows = conn.execute(
            text(
                "SELECT chunk_id, distance FROM smoke_vecs "
                "WHERE embedding MATCH :q AND k = 3 "
                "ORDER BY distance"
            ),
            {"q": query},
        ).fetchall()

    assert len(rows) == 3
    top_chunk_id, top_distance = rows[0]
    assert top_chunk_id == 5
    assert top_distance == pytest.approx(0.0)
    # The next two nearest should be neighbours (4 and 6, in some order).
    second_third = {rows[1][0], rows[2][0]}
    assert second_third == {4, 6}


def test_extension_loaded_on_fresh_connection(sqlite_vec_engine):
    """Pool churn: closing a connection and getting a new one still has the extension."""
    with sqlite_vec_engine.connect() as conn1:
        v1 = conn1.execute(text("SELECT vec_version()")).scalar()
    with sqlite_vec_engine.connect() as conn2:
        v2 = conn2.execute(text("SELECT vec_version()")).scalar()
    assert v1 == v2 and v1 is not None
