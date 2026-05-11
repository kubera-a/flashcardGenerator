#!/usr/bin/env python3
"""
One-shot benchmark for sqlite-vec flat KNN — answers RAG-DECISIONS §9
open question #1 (confirm the M1-Mac Garcia 2024 number on the user's
hardware before R2 commits the latency budget).

Generates N synthetic 1536-dim float32 vectors, inserts them into a
`vec0` virtual table, then runs 100 KNN queries and prints p50/p95
latency in milliseconds.

Usage:
    .venv/bin/python scripts/bench_sqlite_vec.py --n 10000
    .venv/bin/python scripts/bench_sqlite_vec.py --n 50000 --queries 200

Does NOT run under pytest — gated by `if __name__ == "__main__":` and
the file lives in scripts/, not tests/.
"""

from __future__ import annotations

import argparse
import sqlite3
import struct
import time

import numpy as np
import sqlite_vec


def _serialize_vec(vec: np.ndarray) -> bytes:
    """Pack a float32 array as the bytes vec0 expects."""
    return struct.pack(f"{vec.size}f", *vec.astype(np.float32))


def run_bench(n_vectors: int, n_queries: int, dim: int, seed: int = 42) -> None:
    rng = np.random.default_rng(seed)

    conn = sqlite3.connect(":memory:")
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)

    print(f"sqlite-vec version: {conn.execute('SELECT vec_version()').fetchone()[0]}")
    print(f"Building corpus: n={n_vectors} dim={dim}")

    conn.execute(
        f"CREATE VIRTUAL TABLE bench USING vec0("
        f"chunk_id INTEGER PRIMARY KEY, embedding float[{dim}])"
    )

    # Insert in batches to keep memory bounded.
    t0 = time.perf_counter()
    batch_size = 1000
    for batch_start in range(0, n_vectors, batch_size):
        batch_end = min(batch_start + batch_size, n_vectors)
        rows = [
            (i, _serialize_vec(rng.standard_normal(dim)))
            for i in range(batch_start, batch_end)
        ]
        conn.executemany(
            "INSERT INTO bench(chunk_id, embedding) VALUES (?, ?)", rows
        )
    conn.commit()
    insert_s = time.perf_counter() - t0
    print(f"Insert time: {insert_s:.2f}s ({n_vectors / insert_s:.0f} vec/s)")

    # Run KNN queries; record per-query latency.
    latencies_ms: list[float] = []
    for _ in range(n_queries):
        q = _serialize_vec(rng.standard_normal(dim))
        t0 = time.perf_counter()
        conn.execute(
            "SELECT chunk_id, distance FROM bench "
            "WHERE embedding MATCH ? AND k = 10 "
            "ORDER BY distance",
            (q,),
        ).fetchall()
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)

    arr = np.array(latencies_ms)
    p50 = float(np.percentile(arr, 50))
    p95 = float(np.percentile(arr, 95))
    p99 = float(np.percentile(arr, 99))
    print(
        f"KNN flat (n={n_vectors}, k=10, queries={n_queries}): "
        f"p50={p50:.2f}ms p95={p95:.2f}ms p99={p99:.2f}ms"
    )

    conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--n", type=int, default=10000, help="number of vectors (default: 10000)"
    )
    parser.add_argument(
        "--queries", type=int, default=100, help="number of KNN queries (default: 100)"
    )
    parser.add_argument(
        "--dim", type=int, default=1536, help="embedding dim (default: 1536)"
    )
    parser.add_argument(
        "--seed", type=int, default=42, help="numpy seed (default: 42)"
    )
    args = parser.parse_args()
    run_bench(args.n, args.queries, args.dim, args.seed)
