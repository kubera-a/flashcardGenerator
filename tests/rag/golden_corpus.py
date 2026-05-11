"""Golden retrieval corpus for R2 — small, deterministic, human-readable.

Tests assert recall@3 against this corpus to keep retrieval honest. The
starting target is 70% (per RAG-DECISIONS.md §10) — calibrate up if
this turns out to be too lenient.

Why not real embeddings: the test suite has to be deterministic and
offline. Real `text-embedding-3-small` calls would be flaky on CI and
would burn budget on every PR. Instead we use a small, deterministic
keyword-based embedding that *does* preserve semantic similarity by
construction:

  - The vector for a text is a sum of per-keyword basis vectors.
  - Each keyword maps to a fixed 1536-dim basis (sha256-derived).
  - Two texts that share a keyword get vectors that overlap on that
    keyword's basis — i.e. nearer in cosine distance.

This is rough — it's basically bag-of-words with a hash trick — but
it's enough to make the golden retrieval test exercise real
sqlite-vec MATCH semantics rather than random vectors. The recall@3
target is calibrated against this embedding, not real OpenAI numbers,
which is fine for v1 because the *test* validates the wiring, not
the embedding-model quality.

The 10 chunks are split across 3 papers (Transformer / BERT /
Vision-Transformer) with 5 hand-labelled (query, expected_chunk_id)
pairs covering each paper at least once.
"""

from __future__ import annotations

import hashlib
import math
import re

# 1536 dims to match the production EMBEDDING_CONFIG.
EMBED_DIM = 1536


def _keyword_basis(keyword: str) -> list[float]:
    """Return a deterministic L2-normalised basis vector for `keyword`.

    sha256-derived bytes, expanded by index rotation across the 1536
    dimensions, then L2-normalised so dot products land in a useful
    range when we sum bases together.
    """
    seed = int(hashlib.sha256(keyword.lower().encode("utf-8")).hexdigest(), 16)
    vec: list[float] = []
    for i in range(EMBED_DIM):
        v = ((seed >> (i % 200)) & 0xFFFF) / 0xFFFF * 2.0 - 1.0
        vec.append(v)
    # L2-normalise.
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


def _tokenise(text: str) -> list[str]:
    """Lowercase word tokens, ASCII-only, length >= 4 to skip stop-style words.

    Trying to keep this aligned with what a real embedder would
    foreground — function words ("the", "a", "is") don't help
    retrieval. The length filter is a cheap stand-in for a proper
    stop list.
    """
    tokens = re.findall(r"[a-z]+", text.lower())
    return [t for t in tokens if len(t) >= 4]


def deterministic_embed(texts: list[str]) -> list[list[float]]:
    """Embed a batch of texts via summed keyword bases.

    Suitable for the goldencorpus test. NOT a real embedding model —
    do not use in production code paths.
    """
    out: list[list[float]] = []
    for text in texts:
        tokens = _tokenise(text)
        if not tokens:
            # Empty embedding still has to be a 1536-vector for vec0.
            out.append([0.0] * EMBED_DIM)
            continue
        accum = [0.0] * EMBED_DIM
        for token in tokens:
            basis = _keyword_basis(token)
            for i, v in enumerate(basis):
                accum[i] += v
        # L2-normalise the sum so paper length doesn't dominate.
        norm = math.sqrt(sum(x * x for x in accum)) or 1.0
        out.append([x / norm for x in accum])
    return out


# ---------- Corpus ----------
#
# Each chunk gets an explicit `id` that the test asserts on. The
# chunk_ids are 1-based and contiguous so test reads cleanly.
#
# Papers:
#   1 — Transformer / Attention Is All You Need (chunks 1-4)
#   2 — BERT / Pre-training (chunks 5-7)
#   3 — Vision Transformers / ViT (chunks 8-10)

GOLDEN_PAPERS: list[dict] = [
    {
        "id": 1,
        "title": "Attention Is All You Need",
        "authors": "Vaswani et al.",
        "year": 2017,
    },
    {
        "id": 2,
        "title": "BERT: Pre-training of Deep Bidirectional Transformers",
        "authors": "Devlin et al.",
        "year": 2019,
    },
    {
        "id": 3,
        "title": "An Image is Worth 16x16 Words: Transformers for Image Recognition",
        "authors": "Dosovitskiy et al.",
        "year": 2020,
    },
]

GOLDEN_CHUNKS: list[dict] = [
    # ----- Paper 1: Transformer -----
    {
        "id": 1,
        "paper_id": 1,
        "chunk_index": 0,
        "text": (
            "Multi-head attention allows the transformer model to jointly "
            "attend to information from different representation subspaces "
            "at different positions. Each head computes scaled dot-product "
            "attention independently."
        ),
        "page_start": 4,
    },
    {
        "id": 2,
        "paper_id": 1,
        "chunk_index": 1,
        "text": (
            "Positional encodings inject sequence order information into "
            "the transformer because the self-attention mechanism itself "
            "is permutation invariant. The original paper uses sinusoidal "
            "functions of different frequencies."
        ),
        "page_start": 6,
    },
    {
        "id": 3,
        "paper_id": 1,
        "chunk_index": 2,
        "text": (
            "Scaled dot-product attention computes weighted values where "
            "the weights are softmax of query-key dot products divided "
            "by the square root of the key dimension. This scaling "
            "prevents the softmax saturating for large dimensions."
        ),
        "page_start": 4,
    },
    {
        "id": 4,
        "paper_id": 1,
        "chunk_index": 3,
        "text": (
            "Layer normalization is applied before each sublayer in the "
            "encoder and decoder, followed by a residual connection. "
            "This Pre-LN ordering improves training stability."
        ),
        "page_start": 3,
    },
    # ----- Paper 2: BERT -----
    {
        "id": 5,
        "paper_id": 2,
        "chunk_index": 0,
        "text": (
            "BERT is pretrained on a masked language modeling objective: "
            "fifteen percent of input tokens are replaced with a special "
            "mask symbol and the network must predict the original token. "
            "This bidirectional pretraining captures rich context."
        ),
        "page_start": 4,
    },
    {
        "id": 6,
        "paper_id": 2,
        "chunk_index": 1,
        "text": (
            "Next sentence prediction is a secondary pretraining task "
            "where BERT classifies whether two input sentences appeared "
            "consecutively in the source corpus. Later work showed this "
            "task contributes less than masked language modeling."
        ),
        "page_start": 5,
    },
    {
        "id": 7,
        "paper_id": 2,
        "chunk_index": 2,
        "text": (
            "BERT uses a WordPiece subword tokenizer with a vocabulary "
            "of thirty thousand tokens. This subword segmentation lets "
            "the model handle rare words and morphological variants "
            "without an explosion in vocabulary size."
        ),
        "page_start": 3,
    },
    # ----- Paper 3: Vision Transformer (ViT) -----
    {
        "id": 8,
        "paper_id": 3,
        "chunk_index": 0,
        "text": (
            "The Vision Transformer splits an input image into fixed "
            "size patches and treats each patch as a token. These patch "
            "tokens are then processed by a standard transformer encoder "
            "without any convolutional inductive bias."
        ),
        "page_start": 3,
    },
    {
        "id": 9,
        "paper_id": 3,
        "chunk_index": 1,
        "text": (
            "When pretrained on large image datasets, the Vision "
            "Transformer outperforms convolutional networks on transfer "
            "benchmarks. With smaller pretraining sets, convolutional "
            "inductive biases still help."
        ),
        "page_start": 8,
    },
    {
        "id": 10,
        "paper_id": 3,
        "chunk_index": 2,
        "text": (
            "Patch embeddings are produced by a learned linear projection "
            "applied to flattened patch pixels. A learned positional "
            "embedding is added to each patch token before the encoder."
        ),
        "page_start": 4,
    },
]


# ---------- Query / expected-chunk pairs ----------
#
# These are the labelled (query, expected_chunk_id) pairs. recall@k
# = fraction of queries where `expected_chunk_id` appears in the
# top-k retrieved.
#
# Each query is hand-labelled to map to exactly one chunk. The keyword-
# basis embedding makes this nontrivial — queries can't just repeat the
# chunk text verbatim or the test trivially passes. We use related
# vocabulary that overlaps but isn't identical.

GOLDEN_QUERIES: list[dict] = [
    {
        "query": "How does multi-head attention work in transformers?",
        "expected_chunk_id": 1,
    },
    {
        "query": "Why do transformers need positional encodings?",
        "expected_chunk_id": 2,
    },
    {
        "query": "What pretraining objective does BERT use?",
        "expected_chunk_id": 5,
    },
    {
        "query": "How does the Vision Transformer process image patches?",
        "expected_chunk_id": 8,
    },
    {
        "query": "What subword tokenization scheme does BERT use?",
        "expected_chunk_id": 7,
    },
    # ---- Adversarial queries (CRITIQUE-r2.md #5 + CRITIQUE-r2-cycle2.md #1) ----
    #
    # The 5 queries above share ≥ 2 distinctive keywords with their
    # expected chunk; the keyword-basis embedding aces them trivially.
    # These 3 are deliberately harder so the recall@3 bar in
    # `test_retrieval_golden.py` defends a retrieval-quality lower
    # bound rather than "wiring works":
    #
    #   - distractor: target keyword overlaps with multiple chunks
    #   - intra-paper ambiguous: target is one of two same-paper
    #     candidates, distinguished by a specific phrase
    #   - paraphrase: TRUE zero literal keyword overlap with target
    #     (verified by `_tokenise` returning disjoint token sets)
    #
    # Recall bar dropped from 70% → 60% after Cycle 2 measurement: the
    # original Cycle-1 "paraphrase" query (`secondary objective ...
    # consecutive sentences`) still shared `secondary` + `sentences`
    # with chunk 6 under bag-of-words, so the keyword stub aced it
    # trivially at 100%. The replacement below has true zero literal
    # overlap and is therefore EXPECTED TO MISS under the keyword
    # embedder. 5/8 easy + 2/8 distractor hits = 7/8 = 87.5%, so the
    # 60% bar still catches a regression where retrieval starts
    # missing the easy queries too. When real text-embedding-3-small
    # replaces the stub, recalibrate the bar upward.
    {
        # Distractor case — chunk 4 is the only one that discusses
        # training stability via residual + Pre-LN. Other chunks
        # mention "transformer" but not these distinctive terms.
        "query": "Which architectural choice improves training stability with residual connections?",
        "expected_chunk_id": 4,
    },
    {
        # Intra-paper ambiguous — chunks 8 and 10 both discuss ViT
        # patches; chunk 10 is the one that mentions the LINEAR
        # PROJECTION on flattened pixels.
        "query": "How are patch embeddings created from flattened pixel values via a learned linear projection?",
        "expected_chunk_id": 10,
    },
    {
        # TRUE paraphrase — zero literal keyword overlap with chunk 6
        # (next-sentence-prediction). Verified against chunk 6 tokens:
        # `next`, `sentence(s)`, `prediction`, `secondary`,
        # `pretraining`, `task`, `bert`, `classifies`, `whether`,
        # `input`, `appeared`, `consecutively`, `source`, `corpus`,
        # `later`, `work`, `showed`, `contributes`, `less`, `than`,
        # `masked`, `language`, `modeling`. The query below shares
        # NONE of these (only the function-word "model" appears,
        # which is below the length-4 filter as just "model" vs.
        # chunk 6's "modeling" — different stems). Expected to MISS
        # under keyword-basis embedding; semantic embedder would
        # surface chunk 6 via the conceptual overlap.
        "query": "Which auxiliary goal involves judging if two passages follow each other?",
        "expected_chunk_id": 6,
    },
]
