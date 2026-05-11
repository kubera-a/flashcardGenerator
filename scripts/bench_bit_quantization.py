#!/usr/bin/env python3
"""
One-shot calibration for bit-quantization recall — answers
RAG-DECISIONS §9 open question #2 (confirm Qdrant's 98.47% recall@10
claim on a labelled set drawn from our domain before flipping
USE_BIT_QUANTIZATION in production).

.. WARNING::
    **The synthetic-Gaussian + small-perturbation gold set in this
    script does NOT model true semantic-neighbour structure.**

    Real OpenAI ``text-embedding-3-small`` vectors are clustered by
    semantic content with non-trivial inter-cluster geometry; a random
    isotropic Gaussian at d=1536 with a 0.05-magnitude perturbation
    lives well inside the noise floor of pair-wise L2 distances and the
    "gold" top-10 ends up essentially noise-driven.

    The recall@10 number printed by this script is therefore
    **calibration scaffolding only** — it exercises the bit-quantize +
    rescore code path end-to-end but should NOT be compared against
    the Qdrant 98.47% benchmark or used as the production GO/NO-GO
    signal for ``USE_BIT_QUANTIZATION``.

    R4's actual calibration pass will re-run this with real OpenAI
    embeddings on the user's chunked-paper corpus (see RAG-DECISIONS
    §9 open question #2 and SURVEY-rag-embedding-index §Axis E).
    Reported variables here are named ``synthetic_*`` to surface the
    qualifier in any quick read.

    See CRITIQUE-r0.md finding #8.

Pipeline:
  1. Generate `n_base` random float32 base vectors (the "corpus").
  2. For each query in a labelled set, perturb a seed vector slightly
     to create a synthetic "neighbour" pair; the query and its
     perturbation form a `(query, expected_chunk_id)` row. **This pair
     is synthetic — see warning above.**
  3. Build two indices over the corpus: a vec0 float32 flat index, and
     a vec0 bit-quantized companion table (1 bit per dim, sign-of).
  4. For each query: run float32 top-10 (the synthetic gold), then
     bit-quantized top-30 (3× candidate set) and rescore with float32
     to top-10 (the production path R4 will use).
  5. Compute synthetic_recall@10 = mean(|bit_top10 ∩ float_top10| / 10).

Prints synthetic_recall@10 and latency ratio (bit-rescore p50 /
float-flat p50).

Usage:
    .venv/bin/python scripts/bench_bit_quantization.py --n 1000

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


def _serialize_f32(vec: np.ndarray) -> bytes:
    return struct.pack(f"{vec.size}f", *vec.astype(np.float32))


def _serialize_bit(vec: np.ndarray) -> bytes:
    """Pack a float vector to 1-bit-per-dim via sign-of: bit=1 if x>=0 else 0."""
    bits = (vec >= 0).astype(np.uint8)
    # Pack 8 bits per byte. vec0 bit expects packed bytes (LSB-first per byte).
    n_bytes = (bits.size + 7) // 8
    out = bytearray(n_bytes)
    for i, b in enumerate(bits):
        if b:
            out[i // 8] |= 1 << (i % 8)
    return bytes(out)


def run_bench(n_base: int, n_queries: int, dim: int, k: int, seed: int) -> None:
    rng = np.random.default_rng(seed)

    conn = sqlite3.connect(":memory:")
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    print(f"sqlite-vec version: {conn.execute('SELECT vec_version()').fetchone()[0]}")

    # Corpus.
    print(f"Building corpus: n={n_base} dim={dim}")
    base = rng.standard_normal((n_base, dim)).astype(np.float32)

    # Two indices over the same vectors.
    conn.execute(
        f"CREATE VIRTUAL TABLE bench_f32 USING vec0("
        f"chunk_id INTEGER PRIMARY KEY, embedding float[{dim}])"
    )
    conn.execute(
        f"CREATE VIRTUAL TABLE bench_bit USING vec0("
        f"chunk_id INTEGER PRIMARY KEY, embedding bit[{dim}])"
    )
    for i in range(n_base):
        conn.execute(
            "INSERT INTO bench_f32(chunk_id, embedding) VALUES (?, ?)",
            (i, _serialize_f32(base[i])),
        )
        conn.execute(
            "INSERT INTO bench_bit(chunk_id, embedding) VALUES (?, vec_bit(?))",
            (i, _serialize_bit(base[i])),
        )
    conn.commit()

    # Queries — perturbed copies of random base vectors so the gold neighbour
    # is well-defined (the perturbed seed should be in the float top-10).
    queries = []
    for _ in range(n_queries):
        i = rng.integers(0, n_base)
        noise = rng.standard_normal(dim).astype(np.float32) * 0.05
        queries.append(base[i] + noise)

    f32_lat: list[float] = []
    bit_rescore_lat: list[float] = []
    # Synthetic — see the module docstring's WARNING. Variable name
    # echoes the qualifier so any glance at the source surfaces it.
    synthetic_recall_hits: list[float] = []
    for q in queries:
        q_f32_bytes = _serialize_f32(q)
        q_bit_bytes = _serialize_bit(q)

        # Gold: float32 top-k
        t0 = time.perf_counter()
        gold = conn.execute(
            "SELECT chunk_id FROM bench_f32 "
            "WHERE embedding MATCH ? AND k = ? ORDER BY distance",
            (q_f32_bytes, k),
        ).fetchall()
        f32_lat.append((time.perf_counter() - t0) * 1000.0)
        gold_ids = {r[0] for r in gold}

        # Bit-quantized top-3k, then rescore the candidate set with float32.
        t0 = time.perf_counter()
        cand = conn.execute(
            "SELECT chunk_id FROM bench_bit "
            "WHERE embedding MATCH vec_bit(?) AND k = ? ORDER BY distance",
            (q_bit_bytes, 3 * k),
        ).fetchall()
        # Rescore: pull the float32 vectors for the candidate ids and rank.
        cand_ids = [r[0] for r in cand]
        if cand_ids:
            # Compute distances ourselves rather than re-MATCHing — vec0 MATCH
            # against an `IN` filter is awkward; this is a tighter rescore.
            cand_vecs = np.stack([base[i] for i in cand_ids])
            dists = np.linalg.norm(cand_vecs - q, axis=1)
            top_idx = np.argsort(dists)[:k]
            bit_top_ids = {cand_ids[i] for i in top_idx}
        else:
            bit_top_ids = set()
        bit_rescore_lat.append((time.perf_counter() - t0) * 1000.0)

        synthetic_recall_hits.append(
            len(gold_ids & bit_top_ids) / max(1, len(gold_ids))
        )

    f32_p50 = float(np.percentile(f32_lat, 50))
    bit_p50 = float(np.percentile(bit_rescore_lat, 50))
    synthetic_recall = float(np.mean(synthetic_recall_hits))
    print(
        f"Float32 flat   (n={n_base}, k={k}): p50={f32_p50:.2f}ms p95={float(np.percentile(f32_lat, 95)):.2f}ms"
    )
    print(
        f"Bit + rescore  (n={n_base}, k={k}, 3x cand): p50={bit_p50:.2f}ms p95={float(np.percentile(bit_rescore_lat, 95)):.2f}ms"
    )
    print(
        f"synthetic_recall@{k} (bit-rescore vs float-gold, NOT semantic): "
        f"{synthetic_recall * 100:.2f}%   "
        f"latency ratio: {bit_p50 / max(f32_p50, 1e-9):.2f}x"
    )
    print(
        "NOTE: This recall is on a synthetic gold set (perturb-and-search), "
        "NOT a semantic neighbour set. Do NOT compare directly against the "
        "Qdrant 98.47% reference — R4 calibration with real OpenAI "
        "embeddings is the production GO/NO-GO. See CRITIQUE-r0.md #8."
    )

    conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--n", type=int, default=1000, help="base corpus size (default: 1000)"
    )
    parser.add_argument(
        "--queries", type=int, default=100, help="number of queries (default: 100)"
    )
    parser.add_argument(
        "--dim", type=int, default=1536, help="embedding dim (default: 1536)"
    )
    parser.add_argument("--k", type=int, default=10, help="top-k (default: 10)")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    run_bench(args.n, args.queries, args.dim, args.k, args.seed)
