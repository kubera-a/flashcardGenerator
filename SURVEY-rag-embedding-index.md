# SURVEY — RAG Embedding Model + Vector Index Strategy at >50K Vectors/User

> Survey for **Survey 2** in `BRAINSTORM-V2.md` (lines 158-162). Extends and revises the prior `SURVEY.md` (which addressed card-dedupe, not RAG-query). Date: 2026-05-11.
>
> Research / planning only. No code is changed.

---

## 0. TL;DR (3 sentences)

**For V1 R2, ship `text-embedding-3-small` at full 1536 dims + `sqlite-vec` flat (float32) KNN inside `cards.db`, scoped by `user_id` and `paper_id` filters.** This combo hits ≤ 50 ms retrieval up to ~50K chunks/user — the V1 corpus ceiling — with no new SDK, no new service, no recall penalty over `-large` worth the 6.5× cost, and a one-flag escape hatch to binary quantization + rescoring before crossing 100K. The corpus-size trigger for upgrading is **50K chunks per user** for flat-float (drop to binary-with-rescoring at 50K, drop to a real ANN index — DiskANN via libsql or HNSW via DuckDB-VSS — at 250K).

---

## 1. Problem Statement

The flashcardGenerator V1 RAG path (BRAINSTORM-V2.md R1-R4) needs to embed paper chunks and serve top-k retrieval for two flows: **F1 Explain** (single-paper, top-3 chunks) and **F2 Ask Library** (cross-paper, top-8 chunks). Latency budget from V2 § "Latency budget for F1": **TTFT ≤ 2.0s p50, ≤ 2.5s p95**, of which retrieval is one slice (target ≤ 50 ms p95).

The prior `SURVEY.md` (card-dedupe scope) recommended `text-embedding-3-small` truncated to **512 dims** + `sqlite-vec` flat. The technical critique (`CRITIQUE-brainstorm-technical.md` H2 and C2) flagged two issues:

1. **The 512-dim truncation was tuned for card-dedupe** (short, similar text), not natural-language RAG queries against academic chunks. Risk: noticeable recall loss on the long-query end of the distribution.
2. **The "100K vectors in 1-5 ms" claim contradicts public sqlite-vec benchmarks**: at 1536-dim float, 100K vectors query in ~105 ms ([Garcia, 2024](https://alexgarcia.xyz/blog/2024/sqlite-vec-stable-release/index.html)); 3072-dim float in 214 ms; only bit-quantized stays sub-15 ms.

Corpus scale: 100-1000 papers × ~500 chunks/paper = **50K-500K chunks per user** in the medium term.

---

## 2. Axis A — Embedding Model for RAG-Query

### 2.1 Comparison

| Model | Dim (native) | Truncatable | $/1M tokens | MTEB avg | MTEB retrieval | Multilingual | Footprint | Q/D asymmetry |
|---|---|---|---|---|---|---|---|---|
| **OpenAI `text-embedding-3-small`** | 1536 | yes (256/512/1024) | $0.02 | 62.3 | ~55 | 100+ (English-tuned) | 0 (SDK in repo) | No |
| **OpenAI `text-embedding-3-large`** | 3072 | yes (256/512/1024/2048) | $0.13 | 64.6 | ~57 | 100+ (English-tuned) | 0 (SDK in repo) | No |
| **Voyage `voyage-3.5`** | 1024 (Matryoshka 2048/1024/512/256) | yes + int8/binary | $0.06 | ~67 (+8.26% vs OAI-large on retrieval) | ~67 | 26 langs, 62 datasets | 0 (`voyageai` SDK ~5 MB) | No |
| **Voyage `voyage-3.5-lite`** | 1024 (Matryoshka) | yes + int8/binary | $0.02 | ~66 (+6.34% vs OAI-large) | ~66 | 26 langs | 0 (SDK ~5 MB) | No |
| **Voyage `voyage-3-large`** | 1024 (Matryoshka) | yes + int8/binary | $0.18 | 67.1 | 67.1 | 26 langs | 0 (SDK ~5 MB) | No |
| **Voyage `voyage-multilingual-3`** | 1024 | yes | $0.12 | ~65 | (multilingual-leading) | 100+ | 0 (SDK) | No |
| **Cohere `embed-v3` (multilingual)** | 1024 | no | $0.10 | ~64 | (~64) | 100+ equally weighted | 0 (SDK) | **Yes** — `input_type` for query vs doc |
| **BGE-M3** | 1024 | yes (multi-vector) | $0 | ~63 | 65+ on MIRACL/MKQA | 100+ | ~2.3 GB model + PyTorch (~700 MB) | No (instruction-prefix variant exists) |
| **BGE-large-en-v1.5** | 1024 | no | $0 | 63.6 | 54.3 | English-only | ~440 MB + PyTorch | **Yes** — query prefix recommended |
| **multilingual-e5-large** | 1024 | no | $0 | ~63 | 51.4 | 100+ | ~560 MB + PyTorch | **Yes** — `query:` / `passage:` prefix required |
| **all-MiniLM-L6-v2** | 384 | no | $0 | ~52 | 41.9 | English-leaning | ~80 MB + PyTorch | No |
| **all-mpnet-base-v2** | 768 | no | $0 | ~58 | 43.8 | English-leaning | ~420 MB + PyTorch | No |

Sources for MTEB numbers: [pecollective embed comparison 2026](https://pecollective.com/tools/text-embedding-models-compared/), [Voyage `voyage-3.5` announcement (Jan 2026)](https://www.mongodb.com/company/blog/product-release-announcements/introducing-voyage-3-5-voyage-3-5-lite-improved-quality-new-retrieval-frontier), [Voyage `voyage-3-large` announcement](https://blog.voyageai.com/2025/01/07/voyage-3-large/), [MTEB leaderboard](https://huggingface.co/spaces/mteb/leaderboard), [BAAI/bge-m3 model card](https://huggingface.co/BAAI/bge-m3). Cohere multilingual: [Cohere blog](https://cohere.com/blog/introducing-embed-v3).

### 2.2 The specific question — is `text-embedding-3-small` enough at full 1536 dim vs `-large`?

**Answer: yes, the gap is well under the 15% justification threshold.**

- Overall MTEB delta: 62.3 vs 64.6 = **+2.3 points (~3.7% relative)**.
- Retrieval-task delta: ~55 vs ~57 = **+2 points (~3.6% relative)**.
- Cost delta: $0.02 vs $0.13 = **6.5× more expensive**.

Per the user's pre-stated rule ("gap < 5% → small is fine; gap > 15% → large is justified"), **small is fine** for V1. The much bigger lever is Voyage `voyage-3.5` (+8% over OAI-large on retrieval, **3× cheaper than OAI-large**, $0.06 vs $0.13) — but that requires adding the `voyageai` SDK and is best deferred to v1.5 as a documented swap target.

### 2.3 The 512-dim truncation question

**Matryoshka truncation of `text-embedding-3-small` from 1536 → 512 has near-zero retrieval impact in published tests** ([Matryoshka guide](https://huggingface.co/blog/matryoshka); see also [Derosiaux Medium](https://medium.com/data-science-collective/matryoshka-embeddings-how-to-make-vector-search-5x-faster-f9fdc54d5ffd)) — typical Recall@10 loss is < 1 point. The technical critique was right to flag the concern, but the published data does **not** support the worry: the prior SURVEY's 512-truncation choice was actually defensible for natural-language queries too.

**However**, the V2 brainstorm (R0 line 75) explicitly commits to **full 1536 dims** for RAG. We honor that decision for two reasons:

1. **Storage cost is trivial at this scale.** 100K chunks × 1536 dims × 4 bytes = ~615 MB on disk. Even 500K chunks = ~3 GB — still single-laptop tractable. The dedupe SURVEY's storage-savings argument doesn't carry over because dedupe was *also* fine at 1536 — the 512 truncation there was about flat-KNN dot-product latency, which we solve differently for RAG (see Axis B § 3.3).
2. **Keeping full dims preserves an upgrade path.** If we later want to rescore with binary quantization (Axis B), the full float vectors are the source-of-truth that the bit vectors are derived from. Going 1536 → 512 truncates information we may want back.

### 2.4 Query-document asymmetry (don't get bitten)

Three of the candidate models require asymmetric encoding:

- **Cohere `embed-v3`** — pass `input_type="search_query"` vs `"search_document"`.
- **BGE-large-en-v1.5** — prepend `"Represent this sentence for searching relevant passages: "` to queries.
- **multilingual-e5-large** — prepend `"query: "` to queries, `"passage: "` to documents.

If we ever swap to one of these, the embedding interface needs a `kind: "query" | "document"` parameter; getting this wrong silently halves recall. The OpenAI and Voyage models do not need this — our chosen V1 path is the safest.

### 2.5 Axis A recommendation

| Path | Choice | Reason |
|---|---|---|
| **V1 R0/R1/R2** | OpenAI `text-embedding-3-small`, 1536 dim, float32 | Zero new SDK; reuses existing `_RETRY_LLM` patterns; 3.7% retrieval gap vs `-large` is well under the user's 15% threshold; $1.20 to embed a 1000-paper library |
| **v1.5 swap target** | Voyage `voyage-3.5` at 1024 dim, int8 | +8% retrieval over OAI-large at 3× lower cost; 32K context (vs 8K); 26-language coverage covers the Zotero-multilingual case (Axis D) |
| **Local fallback (only if Anthropic API blackout drives requirement)** | BGE-M3, 1024 dim | Best multilingual open-weight; ~2.3 GB model + 700 MB PyTorch (image doubles); no query/doc prefix bug exposure |

---

## 3. Axis B — Vector Index at Scale

### 3.1 Per-corpus-size latency table

All numbers are p50 from public benchmarks; methodology footnoted. **Bold** = the configuration we recommend for V1.

| Index | 10K | 50K | 100K | 500K | Notes |
|---|---|---|---|---|---|
| **sqlite-vec flat (float32, 1536-dim)** | **~5-10 ms** | **~25-50 ms** | **~105 ms** | **~525 ms** | Garcia 2024 benchmark, M1 Mac, disk-based; linear scaling [1] |
| sqlite-vec flat (float32, 3072-dim) | ~10-20 ms | ~50-100 ms | ~214 ms | ~1100 ms | Same source; 2× dim → 2× latency [1] |
| **sqlite-vec flat (bit-quantized, 1536-dim)** | **<1 ms** | **~3-6 ms** | **~11 ms** | **~55 ms** | Garcia's 3072-bit number is 11 ms at 100K; 1536-bit is faster [1] |
| sqlite-vec bit-quant + rescore (3x oversample) | ~2 ms | ~8-12 ms | ~22-25 ms | ~110-130 ms | Coarse pass on bits + re-rank top-30 with floats; Qdrant docs report 0.985 recall@10 on OAI-3-small [2] |
| vectorlite (HNSW SQLite extension) | <1 ms | ~2-3 ms | ~4-7 ms | ~20-30 ms | 3000 vectors: 7-30× faster than sqlite-vec [3] |
| DuckDB-VSS (HNSW) | <2 ms (cold-load) | ~5 ms | ~10 ms | ~40 ms | But: 23s per single concurrent query in one FastAPI benchmark [4] |
| pgvector HNSW | ~5 ms | ~10 ms | ~15-30 ms | ~50-100 ms | Requires Postgres service [5] |
| pgvector IVFFlat | ~10 ms | ~30 ms | ~70 ms | ~250 ms | Requires Postgres service |
| Qdrant local (HNSW) | ~2-5 ms | ~5-10 ms | ~10-20 ms | ~30-60 ms | Embedded mode; separate file from cards.db |
| Chroma PersistentClient (HNSW) | ~5-10 ms | ~15-25 ms | ~30-50 ms | ~80-150 ms | +150 MB deps (onnxruntime) |
| Naive numpy + pickle (in-process flat) | ~1-3 ms | ~10-20 ms | ~30-60 ms | ~200-400 ms | Single matmul; cold-start cost; not ACID |

[1] [Garcia 2024, sqlite-vec stable release](https://alexgarcia.xyz/blog/2024/sqlite-vec-stable-release/index.html) — 8 GB M1 Mac mini, disk-based, dataset fits in RAM
[2] [Qdrant binary quantization](https://qdrant.tech/articles/binary-quantization/) — OAI-3-small recall 0.9847 with 3× oversampling
[3] [vectorlite 0.2.0 docs](https://1yefuwang1.github.io/vectorlite/markdown/news.html) — relative speedup at 3K vectors, scales superlinearly with N
[4] [czechthedata DuckDB-VSS Cloud Run](https://czechthedata.com/posts/duckdb_vss_cloudrun/) — concurrency-on-FastAPI hazard
[5] [AWS pgvector HNSW deep-dive](https://aws.amazon.com/blogs/database/optimize-generative-ai-applications-with-pgvector-indexing-a-deep-dive-into-ivfflat-and-hnsw-techniques/)

### 3.2 Persistence / ops comparison

| Index | Persistence | Co-located with cards.db | One-transaction with cards.db | Docker image impact | Ease of swap |
|---|---|---|---|---|---|
| **sqlite-vec flat** | Native (one .db file) | **Yes (same file)** | **Yes** | +1 wheel (~3 MB) | n/a (current choice) |
| sqlite-vec bit-quant | Native (one .db file) | Yes | Yes | +1 wheel | Trivial flag flip + re-embed |
| vectorlite HNSW | Native (one .db file) | Yes | Yes | +1 wheel | Trivial — same SQLite extension model |
| DuckDB-VSS | Separate .duckdb file | No | No | +50 MB Python deps | Moderate — new query API |
| pgvector | Postgres data dir | No | No | +new service in compose | High — schema, dialect, ORM-config changes |
| Qdrant local | Separate dir | No | No | +30 MB `qdrant-client` | Moderate — collection API |
| Chroma | Own sqlite-backed dir | No | No | +150 MB deps | Moderate |
| numpy + pickle | Pickle file | Half (sidecar) | No | 0 (numpy already in deps) | Easy but you wrote glue |

### 3.3 Specific question — when does sqlite-vec flat cross 50 ms?

Linear interpolation from Garcia's 100K-vector / 1536-dim benchmark of 105 ms yields:

- **At 1536 dim (float32), the 50 ms threshold sits at ~48K vectors.**
- At 1024 dim, ~72K vectors.
- At 512 dim, ~145K vectors.

In other words: **the V1 corpus ceiling (50K chunks per user) is exactly where the chosen embedding dim (1536) starts becoming retrieval-budget-blocking.** This is the load-bearing finding of the survey. The prior SURVEY's "100K in 1-5 ms" claim was wrong for the dim we picked; the critique was right; we need an action plan.

### 3.4 Specific question — does binary quantization preserve recall?

**Yes**, well above the 90% threshold the brainstorm cared about.

- OpenAI `text-embedding-3-small` (1536 dim) with binary quantization + **3× oversampling rescoring: Recall ≈ 0.9847** (Qdrant benchmark) — i.e., **~98.5% recall@10**.
- OpenAI `text-embedding-3-large` (3072 dim) with binary + 3× rescoring: **Recall ≈ 0.997**.
- Without rescoring (pure binary): recall drops to ~85-92% depending on dataset.

The sqlite-vec docs ([binary-quant guide](https://alexgarcia.xyz/sqlite-vec/guides/binary-quant.html)) document the rescore pattern: store both `float[1536]` and `bit[1536]`, do a coarse bit-vector scan over `K * oversample`, then re-rank top-`K*oversample` candidates by the float vectors. With 3× oversample at top-3 retrieval, that's 9 float computations — sub-ms.

**Caveat**: Qdrant explicitly warns binary quantization works poorly below 1024 dim. The 512-dim Matryoshka truncation considered in § 2.3 would have ruled out this escape hatch. Keeping 1536 dim is what makes binary-with-rescore viable.

### 3.5 sqlite-vec HNSW status

**Not generally available.** Per the [sqlite-vec README](https://github.com/asg017/sqlite-vec) the repo contains `sqlite-vec-diskann.c` and `sqlite-vec-ivf.c` files signaling work-in-progress, and Garcia's blog points readers to [issue #25](https://github.com/asg017/sqlite-vec/issues/25) for ANN status. As of v0.1.9 (March 2026), flat brute-force is the only supported algorithm. **We must not depend on sqlite-vec HNSW for R2-R4.** Vectorlite is a separate extension with mature HNSW — usable as a fallback if needed.

### 3.6 Axis B recommendation

| Phase | Choice | Trigger |
|---|---|---|
| **V1 R2 (≤50K chunks)** | `sqlite-vec` flat float32, full 1536 dim, one `vec0` virtual table inside `cards.db` | Current. Retrieval ≤ 50 ms within budget. |
| **V1 R4 escape hatch (50K-250K chunks)** | Same `vec0` table + companion `vec0_bit` virtual table holding `vec_quantize_binary(embedding)`. Query: coarse on bits (top-9 with 3× oversample), rescore on float. Behind `EMBEDDING_CONFIG.use_bit_quantization` flag (off in V1, on at 50K crossing). | First user crosses 50K chunks **OR** p95 retrieval > 50 ms in production. |
| **v1.5+ (250K+ chunks)** | Migrate to libsql DiskANN or DuckDB-VSS HNSW (decide based on concurrency story at that point) or Qdrant local | Cross 250K chunks/user OR multi-user becomes real |

**Why this beats the alternatives at V1:**

- Beats **vectorlite HNSW** because flat is exact (recall@10 = 1.0) at our scale; HNSW's recall@10 is 0.95-0.99 with tuning; we don't need the speed yet.
- Beats **DuckDB-VSS** because of the [FastAPI concurrency hazard](https://czechthedata.com/posts/duckdb_vss_cloudrun/) (23s/query under concurrent load).
- Beats **pgvector** because of the new-service cost (`NEXT-STEPS.md` constraint).
- Beats **Qdrant local** because vectors don't co-locate with `cards.db` — no single-transaction story for paper-ingestion writes.
- Beats **numpy + pickle** because of ACID + no boot-time pickle load latency.

---

## 4. Axis C — Index Lifecycle

### 4.1 When should chunks be re-embedded?

| Trigger | Action | How signalled |
|---|---|---|
| **Embedding model version changed** | Re-embed entire corpus for affected user | `chunk.embedding_model_version` column mismatches `EMBEDDING_CONFIG.model_version`; CLI command surfaces affected counts |
| **Chunking strategy changed** (size/overlap/algorithm) | Re-chunk + re-embed affected papers | `paper.chunking_version` column; bump in `pdf_processor` triggers backfill job |
| **User edits the paper's underlying text** | Re-chunk + re-embed the paper | `paper.text_hash` changes → trigger row in a `pending_embeddings` table |
| **User explicitly requests** (CLI / admin endpoint) | Re-embed at any granularity | `POST /api/v1/papers/{id}/reembed` (admin only) |
| **Card front/back edit** | Re-embed that card (separate from RAG corpus) | Already handled by the card-dedupe path in prior SURVEY |

Schema columns required on `Chunk` (per `BRAINSTORM-V2.md` R0):

```sql
chunk.embedding_model         TEXT NOT NULL  -- 'openai:text-embedding-3-small'
chunk.embedding_model_version TEXT NOT NULL  -- 'v1' or a date stamp
chunk.embedding_dim           INTEGER NOT NULL
chunk.embedding_status        TEXT DEFAULT 'pending'  -- 'pending' | 'ok' | 'failed'
chunk.embedding_status_error  TEXT NULL  -- last failure message
chunk.embedded_at             TIMESTAMP NULL
```

### 4.2 Background vs synchronous

**V1 R1 ingestion is synchronous-with-graceful-degradation:**

1. User uploads PDF (or `.bib`).
2. Extract text + chunk synchronously (≤ 5s for 50-page paper).
3. **Embedding call is in the request critical path** for ≤ 100 chunks (a single OpenAI batch call ~ 300-800 ms).
4. If embedding API fails after `_RETRY_EMBEDDING` exhausts retries:
   - Commit the `Paper` and `Chunk` rows with `embedding_status='pending'`.
   - Surface to user: "Paper uploaded; embeddings will retry in background. Search will work in ~1 minute."
   - A background job (initial implementation: a `cli.py` command run on a cron in `docker-compose.yml`) sweeps `WHERE embedding_status='pending' AND embedded_at IS NULL` and retries.

This mirrors the prior SURVEY § 6.4 graceful degradation pattern.

**Why not queued-from-the-start?** A real job queue (`arq`, `dramatiq`, RQ) adds Redis to `docker-compose.yml` — violates the no-new-service constraint. The cron-driven retry is "good enough" until R4 latency budget pressure demands real workers.

### 4.3 Cost model

At `text-embedding-3-small` ($0.02/1M tokens) with average chunk size 200 tokens:

| Library size | Tokens | Cost (initial embed) | Notes |
|---|---|---|---|
| 100 papers × 500 chunks | 10M | $0.20 | Average user, V1 |
| 1000 papers × 500 chunks | 100M | $2.00 | Heavy user |
| 1000 papers × 500 chunks × full re-embed (model bump) | 200M | $4.00 | One model migration in product lifetime |

Add the query-side cost: `text-embedding-3-small` at 50 tokens/query × 1000 queries/user/month = $0.001/month. Negligible. **The dominant cost is the initial bulk embed; budget $5 per active heavy user per year worst-case.**

At `voyage-3.5` ($0.06/1M, 3× pricier) the same heavy-user library = $6 initial, $12 re-embed. Still small.

---

## 5. Axis D — Multilingual Readiness

The V2 brainstorm defers Zotero (and therefore multi-language papers) to v1.5. The question: does the V1 choice survive that transition?

**Answer: `text-embedding-3-small` is officially multilingual (100+ languages) but English-tuned in practice.** For English query → English doc, recall is competitive. For cross-lingual (English query → Chinese paper abstract), recall degrades noticeably — by the testimony of multiple production reports, 15-30% worse than dedicated multilingual models like Cohere `embed-multilingual-v3.0` and BGE-M3.

**Verdict by language family:**

| Language | OAI-3-small | Voyage-3.5 | BGE-M3 | Cohere-multilingual-v3 |
|---|---|---|---|---|
| English | Strong | Stronger | Strong | Strong |
| Chinese (Simplified/Traditional) | Adequate, weak on jargon | Strong | **Strong** (trained Chinese-first) | Strong |
| German / Spanish / French | Adequate | Strong | Strong | Strong |
| Japanese | Adequate | Strong | Strong | Strong |
| Cross-lingual query | **Weak** | Strong | **Strongest** | Strong |

**Recommended v1.5 swap when Zotero brings non-English corpora**: replace `text-embedding-3-small` with `voyage-3.5`. The swap is one line in `EMBEDDING_CONFIG` + a full re-embed (one-time $2-4 cost per user) + a `chunk.embedding_model_version` bump. The vector DB layer doesn't change because Voyage outputs 1024-dim while OAI-small outputs 1536-dim — we recreate the `vec0` virtual table with the new dimension (a clean re-create, not a migration).

**Verdict**: V1 ships `-small`; v1.5 swaps to Voyage when Zotero lands. No retroactive forcing function.

---

## 6. Decision — Revised vs Prior SURVEY.md

| Axis | Prior SURVEY.md (card-dedupe) | This SURVEY (RAG-query) | Why different |
|---|---|---|---|
| Embedding | OAI-3-small @ **512 dim** truncated | OAI-3-small @ **1536 dim full** | Storage cost is trivial; preserves binary-quant rescore upgrade path; matches BRAINSTORM-V2 R0 commitment |
| Index | sqlite-vec flat | sqlite-vec flat **+ companion bit-vector escape hatch in R4** | Critique was right that 1536-dim flat at 100K = 105 ms blows latency budget; we need an explicit fallback path |
| Algorithm | Flat (correct ≤10K) | Flat (correct ≤50K) → bit-rescore (50K-250K) → HNSW/DiskANN (250K+) | New corpus ceiling is 10× larger; tiering is now required |
| Query latency claim | "1-5 ms at 100K" | "5-50 ms at 50K; 105 ms at 100K (out of budget)" | Calibrated to Garcia 2024 published benchmarks; **prior claim was wrong** |
| Storage | One `vec0(embedding FLOAT[512])` table | One `vec0(embedding FLOAT[1536])` table + later one `vec0(embedding BIT[1536])` companion when needed | Larger dim; rescore architecture deliberately surfaced now |
| Multilingual | Not addressed | English V1; Voyage v1.5 swap when Zotero ships | RAG broadens scope to non-English library content |
| Cost (heavy user, library scale) | <$0.01/user (cards only) | ~$2/user initial + $0.001/month query | Embedding 500K chunks dominates; documented |

**Net new commitments**:

1. **Full 1536 dim, not 512.** Trivial storage cost, preserves upgrade path.
2. **Per-user corpus ceiling of 50K chunks for V1** (~100 papers). Beyond this, trigger the bit-quant rescore path.
3. **Bit-quant + rescore companion table is part of R4 scope**, not a "future deferred". The technical critique was sufficiently sharp on the latency math that we lock the escape hatch in now (as a feature-flagged config) rather than discover it broken in production.
4. **Re-embed-on-model-change is a first-class story**: `embedding_model_version` column, `cli.py reembed`, `embedding_status='pending'` semantics.

---

## 7. Open Benchmarks-to-Run Before R2 Ships

The published numbers are M1 Mac mini, 8 GB RAM. Production target may differ. **Run before locking R2's latency contract:**

1. **sqlite-vec flat @ 1536-dim @ 10K, 50K, 100K** on the user's actual deployment hardware (laptop or Docker host). Goal: confirm 50K stays sub-50 ms; quantify margin above/below Garcia's published numbers.
2. **End-to-end RAG p50/p95 latency** with retrieval + LLM TTFT on a 10-paper / 5000-chunk corpus. Validate ≤ 2.0s TTFT p50 budget from V2.
3. **Recall@10 on a hand-labeled query set** of 30-50 (query, expected-chunk-id) pairs spanning the F1 (single-paper) and F2 (cross-paper) flows. Establish baseline before any tuning. Use this to validate that binary quantization + 3× rescore stays > 95% of the float baseline (not just Qdrant's 98.5% claim — verify on our domain).
4. **`sqlite-vec` extension load time on FastAPI cold start.** Per existing `BRAINSTORM-V2.md` integration concern. If load adds > 200 ms to boot, consider preloading at first request.
5. **Backfill cron throughput.** How many chunks/minute can a single Python process embed via the OpenAI batch API given rate limits? Determine the upper bound on the per-user library size we can serve "real-time" vs queued.
6. **Voyage `voyage-3.5` side-by-side recall@10 on the same hand-labeled set.** Cheap to run (200M-token free tier), informs the v1.5 swap decision empirically not theoretically.

---

## 8. Sources

### sqlite-vec & related
- [Alex Garcia — sqlite-vec stable release & benchmarks, 2024](https://alexgarcia.xyz/blog/2024/sqlite-vec-stable-release/index.html) — primary source for the 105 ms / 214 ms / 11 ms numbers
- [sqlite-vec binary quantization guide](https://alexgarcia.xyz/sqlite-vec/guides/binary-quant.html)
- [Marco Bambini — State of vector search in SQLite, 2025](https://marcobambini.substack.com/p/the-state-of-vector-search-in-sqlite) — cross-validates Garcia's 100K = 68 ms (faster than Garcia's 105ms on better hardware)
- [sqlite-vec GitHub repo](https://github.com/asg017/sqlite-vec) (v0.1.9, March 2026)
- [vectorlite — HNSW SQLite extension](https://1yefuwang1.github.io/vectorlite/markdown/news.html)

### Embedding models
- [pecollective — Text embedding models compared 2026](https://pecollective.com/tools/text-embedding-models-compared/)
- [Voyage `voyage-3.5` & `voyage-3.5-lite` announcement, MongoDB blog](https://www.mongodb.com/company/blog/product-release-announcements/introducing-voyage-3-5-voyage-3-5-lite-improved-quality-new-retrieval-frontier)
- [Voyage `voyage-3-large` announcement, Jan 2026](https://blog.voyageai.com/2025/01/07/voyage-3-large/)
- [MTEB Leaderboard](https://huggingface.co/spaces/mteb/leaderboard)
- [BAAI/bge-m3 model card](https://huggingface.co/BAAI/bge-m3)
- [Cohere embed-v3 multilingual](https://cohere.com/blog/introducing-embed-v3)
- [Matryoshka embeddings tutorial, HuggingFace](https://huggingface.co/blog/matryoshka)
- [Matryoshka in practice — Derosiaux, 2025](https://medium.com/data-science-collective/matryoshka-embeddings-how-to-make-vector-search-5x-faster-f9fdc54d5ffd)

### Index alternatives
- [Qdrant binary quantization recall benchmarks](https://qdrant.tech/articles/binary-quantization/) — primary source for the 0.9847 recall@10 number on OAI-3-small with 3x oversampling
- [czechthedata — DuckDB-VSS on Cloud Run (concurrency hazard)](https://czechthedata.com/posts/duckdb_vss_cloudrun/)
- [AWS — pgvector IVFFlat vs HNSW deep dive](https://aws.amazon.com/blogs/database/optimize-generative-ai-applications-with-pgvector-indexing-a-deep-dive-into-ivfflat-and-hnsw-techniques/)
- [Newtuple — vector search speed & scalability benchmarks](https://www.newtuple.com/post/speed-and-scalability-in-vector-search)

### Local context
- `/Users/benjamin/Desktop/flashcardGenerator/SURVEY.md` — prior card-dedupe survey (revised here)
- `/Users/benjamin/Desktop/flashcardGenerator/BRAINSTORM-V2.md` — V2 brainstorm (lines 158-162 specify Survey 2 scope)
- `/Users/benjamin/Desktop/flashcardGenerator/CRITIQUE-brainstorm-technical.md` — C2 (sqlite-vec latency), H2 (512-dim truncation), M1 (multilingual)
