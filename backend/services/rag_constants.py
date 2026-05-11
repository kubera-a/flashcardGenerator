"""Single source of truth for RAG tuning knobs.

Extracted from `rag_service.py` + `api/v1/rag.py` per CRITIQUE-r3.md #14
so the constants are discoverable in one file rather than scattered
across service + route + frontend modules. The existing modules continue
to expose the same names by re-exporting from here — no public-API
breaking change.

Constant rationale lives next to each value (the "why this number"
comments are what makes the file useful; if you change a constant,
update the rationale too). The R2 cycle-2 finding noted that magic
numbers silently degrade at top_k=20; this module makes the guardrail
discoverable.
"""

from __future__ import annotations

# Default `top_k` per the locked RAG-DECISIONS.md §1 latency table:
#   - Explain (single paper) ranks 3 chunks
#   - Ask Library (cross-library) ranks 8 chunks
DEFAULT_TOP_K_SINGLE_PAPER = 3
DEFAULT_TOP_K_CROSS_LIBRARY = 8

# Hard cap on `top_k` at the API boundary so a runaway client can't
# bypass the latency budget. 20 is the absolute ceiling (defaults are
# 3/8 above); below that ceiling the route layer still enforces the
# bounds in HTTPException(422). 0 and negatives are rejected at MIN_TOP_K.
MIN_TOP_K = 1
MAX_TOP_K = 20

# Over-fetch multiplier for the paper_id-filter case (CRITIQUE-r2.md #8).
# The vec0 module returns the nearest `knn_k` chunks across the WHOLE
# corpus regardless of any post-JOIN predicate, so when a `paper_id`
# filter is set we pull more than `top_k` from vec0 to be confident at
# least `top_k` belong to the requested paper. 20x is a defensive
# over-fetch that handles the case where the requested paper's nearest
# chunks rank 20x deeper than the global top in distance space.
PAPER_ID_OVERFETCH_MULTIPLIER = 20

# Find-related-papers over-fetch. The product surface is "top-N papers"
# rather than "top-N chunks", so we want to see many chunks per paper
# (so aggregation can prefer papers with multiple relevant passages)
# rather than chase the absolute nearest chunks. Calibrated cap below
# honours the full 30× multiplier at the top_k=20 route ceiling.
RELATED_PAPERS_OVERFETCH_MULTIPLIER = 30

# Cap calibrated so the LARGEST multiplier in use holds at the upper
# bound of valid `top_k`. The route layer caps `top_k` at MAX_TOP_K
# (20), so the cap must be at least
# `MAX_TOP_K * max(PAPER_ID_OVERFETCH_MULTIPLIER, RELATED_PAPERS_OVERFETCH_MULTIPLIER)`.
#
# CRITIQUE-r2-cycle2 #5 raised this to 400 when the only multiplier was
# 20×. CRITIQUE-r4 #2 caught that the new 30× related-papers multiplier
# silently degraded to 20× at top_k=20 because 600 > 400 → was clamped
# to 400. Cap now derives from the multipliers so adding a new one
# automatically lifts the ceiling. Flat-KNN over a v1-scale (≤50K-chunk)
# corpus at k=600 is still single-digit milliseconds, so the higher cap
# has no perf cost.
PAPER_ID_OVERFETCH_MAX = MAX_TOP_K * max(
    PAPER_ID_OVERFETCH_MULTIPLIER,
    RELATED_PAPERS_OVERFETCH_MULTIPLIER,
)  # = 20 * 30 = 600


# Bit-quantization rescore: when USE_BIT_QUANTIZATION is on, we pull
# RESCORE_FACTOR * top_k candidates from the bit-quantized index and
# re-rank them against the float32 source-of-truth. 3x is the
# canonical Qdrant/RAG-DECISIONS §2.2 choice — preserves 98.47%
# recall@10 in published benchmarks.
BIT_QUANTIZATION_RESCORE_FACTOR = 3
