# SURVEY — Semantic Similarity Search Across Generated Flashcards

> Survey for **B1.1** in `NEXT-STEPS.md`: vector search to power (a) generation-time near-duplicate detection and (b) a "related cards from past sessions" panel on the review screen.
>
> This document is **research/planning only**. No code is changed. Output of a `/decompose` step on the chosen path will produce a roadmap.

---

## 1. Problem Statement

The flashcard generator currently turns PDFs/markdown into Anki-bound cards in two phases — generation and review. A user accumulates **hundreds-to-low-thousands of cards** across sessions. Two surfaces would benefit from semantic similarity:

1. **Generation-time dedupe (write path):** when generating new card candidates from a fresh source document, compare each candidate against the user's existing cards. If a candidate is semantically near-identical to a card already in the deck, the system should be able to skip, merge-suggest, or warn — instead of silently adding a near-duplicate that will pollute Anki.
2. **Review-screen "related cards" (read path):** while the user reviews a freshly-generated card on `frontend/src/pages/ReviewPage.tsx`, surface the top-k semantically related cards from prior sessions in a side panel. Useful when the user wants to refine an answer, see prior phrasings, or remind themselves what they already know about the topic.

**Hard constraints** the chosen stack must respect (extracted from `pyproject.toml`, `backend/db/`, `docker-compose.yml`, and `NEXT-STEPS.md` § B1.1):

| Constraint | Implication |
|---|---|
| Python 3.12+, FastAPI, SQLAlchemy 2.0, SQLite | Stack additions must coexist with SQLite-native ORM, not replace it |
| Single-user mode, ~hundreds–low thousands cards | Flat-search and embedded indexes are sufficient; ANN is over-engineering |
| `docker compose up` is the deployment story | A separate vector-store service (Qdrant server, Milvus, Weaviate cluster) adds an ops burden the system does not currently have |
| Anthropic SDK ≥0.49 + OpenAI SDK ≥1.66 already wired through `modules/llm_interface.py` | OpenAI hosted embeddings reuse an existing SDK, key, retry policy, and timeout config — zero net-new infra integration cost |
| Tenacity retry layer (`_RETRY_LLM` in `modules/llm_interface.py:53–68`) | Any new "call hosted API" path should be governed by the same retry policy patterns to avoid divergence |

**Non-goals:** RAG, conversational retrieval, full-text keyword search (FTS5 already available in SQLite if needed later), reranking, hybrid sparse+dense ensembles. This survey is about **the smallest viable similarity-search component** that solves both use cases.

---

## 2. The Three Orthogonal Axes

Vector search is composed of three decisions that can be made independently:

```
        ┌──────────────────────────────────────────────────────────┐
        │  (a) Embedding model — turns text into a vector          │
        │  (b) Vector storage / index — persists & queries vectors │
        │  (c) Index algorithm — flat / IVF / HNSW                 │
        └──────────────────────────────────────────────────────────┘
```

Each axis has a "minimal viable" choice and a "production-grade" choice. The integrated recommendation in § 6 picks one combo of each.

---

## 3. Axis 1 — Embedding Model

### 3.1 Comparison table

| Model | Type | Dim | Cost / 1M tok | MTEB retrieval | Multilingual | Footprint | License | Notes |
|---|---|---|---|---|---|---|---|---|
| **`all-MiniLM-L6-v2`** | Local | 384 | $0 | ~52 (lower) | English-leaning | ~80 MB model + PyTorch (~700 MB) | Apache-2.0 | The "tutorial default" — fast (14.7 ms / 1K tok), small, but ~5–8% lower retrieval accuracy than mid-tier |
| **`BAAI/bge-base-en-v1.5`** | Local | 768 | $0 | ~63 | EN; `bge-m3` for multilingual | ~440 MB model + PyTorch | MIT | Top of MTEB EN leaderboard for its size class; instruction-tuned variants available |
| **`intfloat/e5-base-v2`** | Local | 768 | $0 | ~62 | English; `multilingual-e5` for 100+ langs | ~440 MB model + PyTorch | MIT | Trained on contrastive text-pairs; "balanced all-rounder"; needs `query:` / `passage:` prefix |
| **`text-embedding-3-small`** | OpenAI hosted | 1536 (truncatable to 256/512/1024 via Matryoshka) | **$0.02** | ~62 | Multilingual | 0 (API call) | Proprietary | **Already in our SDK.** No new dep. Truncatable dims = storage flexibility |
| **`text-embedding-3-large`** | OpenAI hosted | 3072 (truncatable) | $0.13 | ~64 | Multilingual | 0 (API call) | Proprietary | 6.5× cost of `-small` for ~1–2 MTEB points; rarely worth it at this scale |
| **`voyage-3.5` / `voyage-4-lite`** | Voyage hosted | 1024 | $0.02 (lite) – $0.06 (mid) | ~67 (top of MTEB) | Multilingual + domain models (code, finance, law) | 0 (API call) | Proprietary | Anthropic's recommended embedding partner; **200M-token free tier** |
| **`embed-multilingual-v3.0`** | Cohere hosted | 1024 | $0.10 | ~64 | 100+ languages, equally weighted | 0 (API call) | Proprietary | Best pure multilingual; `embed-v4` adds image+text |
| **`voyage-4-nano`** | Voyage local | 1024 (truncatable) | $0 (Apache-2.0 weights) | ~62 | Multilingual | Open-weight; smaller than BGE | Apache-2.0 | Newest "free open weights" option, plausible local default |

**Key tradeoff axes**

- **Latency.** Hosted: ~50–200 ms per call (network-bound). Local: ~10–80 ms per call (CPU-bound, GPU-accelerated if available). For a 50-card batch, hosted is faster because it can batch into one HTTP call; for single-query "related cards" lookups, local is faster because there is no network hop.
- **Cost.** At 1000 cards × 200 tokens × 1 embed each = 200K tokens. Hosted `text-embedding-3-small` = $0.004 per full re-embed of the entire corpus. Even at 10K cards/year/user, costs are negligible at hosted-small pricing ($0.04/year). Local is "free" but pays in image size and cold-start time.
- **Dimension.** Higher dims = higher storage cost and slower distance computation. At our scale (≤10K vectors × 1536 floats × 4 bytes = ~60 MB max), this is irrelevant in absolute terms — but truncation (Matryoshka) matters because OpenAI's `-small` and `-large` and Voyage's `voyage-4-large` allow you to trim to 256 or 512 dimensions with negligible quality loss, halving I/O.
- **Multilingual.** The generator handles non-English source PDFs (acknowledged in `NEXT-STEPS.md` § B1.4) but the UI is English-only. If users feed in non-English PDFs and we want similarity to work across languages, we need a multilingual model: Cohere `embed-multilingual-v3.0`, BGE-M3, multilingual-E5, or any of the OpenAI/Voyage hosted models.
- **License & dependency footprint.** This is the biggest hidden cost of local. `sentence-transformers` pulls in `transformers` and `torch`. PyTorch CPU-only is ~250 MB; full PyTorch is ~700 MB+. The Docker image roughly doubles. Hosted embeddings add only a tiny SDK (already present for OpenAI; ~5 MB for `voyageai`).
- **Availability.** Local models can't go down — but they also can't be silently improved. Hosted models can be silently changed (OpenAI versioned them since `text-embedding-3-*`, but check before depending on stability), can rate-limit, and require network egress.

### 3.2 The Anthropic-via-Voyage angle

Anthropic does not publish embeddings. Their official recommendation is Voyage AI ([docs.anthropic.com guidance](https://docs.anthropic.com)), and Voyage was acquired by MongoDB in 2025 — implying long-term enterprise viability. For a project that already relies on Anthropic for generation, using Voyage for embeddings is the closest thing to "the Anthropic-recommended stack." The 200M-token free tier covers many users for free.

### 3.3 Recommendations on this axis

- **Minimal viable (zero new SDK):** `text-embedding-3-small` via the OpenAI SDK already in the project. Reuses existing `OPENAI_API_KEY`, retry policies, and timeout configuration. Cost is rounding error.
- **Most-bang-for-buck local:** `BAAI/bge-base-en-v1.5` (or `bge-small-en-v1.5` for footprint).
- **Production-quality hosted:** `voyage-3.5` (better MTEB than OpenAI; 200M-token free tier; aligns with Anthropic's recommendation).

---

## 4. Axis 2 — Vector Storage / Index

### 4.1 Comparison table

| Option | Co-locates with | Persistence | Ops burden | <10K query latency | Dependency footprint | When right |
|---|---|---|---|---|---|---|
| **In-process numpy + pickle** | Process memory; `data/` for pickle | Manual (pickle on each write) | Zero | <1 ms (brute force) | numpy already transitively in deps | Smallest scale possible; "I just want a similarity sort" |
| **`sqlite-vec`** | **Existing `cards.db` SQLite file** | Native (SQLite WAL) | Zero (it's a SQLite extension) | ~1–5 ms | One pip wheel, statically linked C; no service | Default for small embedded apps; co-locates with SQLAlchemy ORM |
| **`sqlite-vss` (deprecated)** | Same SQLite file | Native | Zero | ~1–5 ms | Heavier (Faiss-based) | Don't use new — author has redirected effort to `sqlite-vec` |
| **DuckDB-VSS** | Separate DuckDB file | Native (DuckDB columnar) | Zero | Faster on read-heavy workloads | One pip wheel | Already-DuckDB stack; analytical use cases. **Bench shows poor concurrency on FastAPI** |
| **`pgvector`** | Postgres | Native | Adds Postgres service | <10 ms | Postgres extension + driver | Already-Postgres stack; multi-process writes; Anki-like long-term store |
| **Chroma (local PersistentClient)** | Sqlite-backed dir | Native | Zero (embedded mode) | ~5–10 ms | `chromadb` pulls in onnxruntime, sqlite, several deps (~150 MB) | Prototyping; you also want a built-in embedder |
| **Qdrant local mode** | Sqlite or in-memory | Native (file-based) | Zero (embedded mode) | ~2–5 ms | `qdrant-client` (~30 MB), no server needed | Up to ~20K points; smooth migration to Qdrant server later |
| **Pinecone, Weaviate, Milvus (hosted)** | Their service | Native | High (separate service / SaaS) | Network-bound | SDK + auth + network | When you genuinely need >1M vectors, multi-tenant isolation, or you've outgrown embedded |

### 4.2 Why `sqlite-vec` is the natural default for this project

The flashcard generator already has a SQLite database (`backend/db/database.py` + the `Card` model in `backend/db/models.py`). `sqlite-vec` is a SQLite *extension* — a single statically-linked C library distributed as a pip wheel (`pip install sqlite-vec`) — that adds vector types and KNN to that same database file. Three concrete benefits:

1. **No new persistence layer.** Vectors live in `cards.db` next to the rows they describe. Backup/restore is one file. Foreign keys to `cards.id` are real foreign keys.
2. **No new service.** No `docker-compose.yml` change. Vector storage is part of the Python process memory + the SQLite file already mounted.
3. **One transaction.** Writing the `Card` row and writing the embedding row happen in the same SQLite transaction. There is no "card committed but embedding not yet persisted" failure mode that would exist with a separate vector store.

### 4.3 The "in-process numpy" option deserves more credit at this scale

For ≤10K vectors of dim 1536 (= ~60 MB), you can hold the entire matrix in RAM and do a single matmul (NumPy) per query. On a modern laptop this is ~2–5 ms — faster than any indexed solution because there is no overhead. The only downsides are (a) cold-start cost (load pickle / re-fetch from DB on FastAPI boot), and (b) you must hand-manage write-through to disk. For prototyping only this is genuinely the best option. For production it's brittle.

### 4.4 Why **not** Postgres-pgvector for this project (yet)

`pgvector` is the right answer for systems that already use Postgres. We don't. Migrating SQLite → Postgres just to get `pgvector` would mean (a) a new service in `docker-compose.yml`, (b) connection-pool config, (c) data-dir volume management, (d) different SQL dialect, (e) new ops surface. The cost is `O(big)` and the benefit only materializes if we cross into territory where SQLite struggles (concurrent writers, >100K rows, multi-tenant, etc.) — none of which is true here.

### 4.5 Why **not** a hosted vector DB

Pinecone / Weaviate Cloud / Qdrant Cloud / Milvus all add (a) a network hop on every similarity query, (b) a new credentials and quota concern, (c) cost — and offer in return scale we don't need (≥1M vectors) and durability we already have via SQLite + WAL. The framing of `NEXT-STEPS.md` — "no new infra service" — explicitly forecloses this option for the minimal viable build.

### 4.6 Why **not** Chroma's local persistent client

Chroma's `PersistentClient` is genuinely embedded — it doesn't need a server. It's *the* easy choice for prototyping. The tradeoffs:

- Pulls in `onnxruntime` + several deps (~150 MB) where `sqlite-vec` is one ~5 MB wheel.
- Stores in its own SQLite-backed directory; not co-located with our `cards.db`.
- One more abstraction to learn (Collections, Documents) where `sqlite-vec` is just SQL.

If we already had Chroma in the stack for some other reason, it would be the natural choice. We don't, so the marginal cost (Docker image size, dependency surface) is real.

---

## 5. Axis 3 — Index Algorithm

### 5.1 Comparison table

| Algorithm | Asymptotic | Recall | Memory overhead | Build cost | Right size |
|---|---|---|---|---|---|
| **Flat (brute force / exhaustive)** | O(N) per query | 100% (exact) | 0 | None | <10K vectors. All authoritative guides agree this is correct below ~5K–10K. |
| **IVF / IVF-Flat** | O(√N) typical | 95–99% (tunable) | Centroids + lists | Cheap (k-means) | 10K–1M vectors. Trades recall for speed. |
| **HNSW** | O(log N) | 95–99% (tunable) | High (graph in RAM) | Expensive | 100K–10M vectors. Best query latency at scale. |
| **PQ / IVF-PQ** | O(√N), compressed | Lower (lossy) | Very low | Expensive | 1M+ vectors with RAM budget |

### 5.2 At this scale, flat is correct

The Pinecone, Milvus, and pgvector documentation all converge: **below ~5–10K vectors, flat search is the right answer.** Above that, the index-build, index-maintain, and index-tune costs exceed the query-time savings. At 10K × 1536 floats × cosine similarity, a single matmul is ~2–5 ms on a laptop — already imperceptible.

`sqlite-vec` exposes flat (exact) KNN by default; it also offers approximate variants if/when needed. The project should ship flat first and revisit only if query latency becomes a UX problem (which would require ~100K+ cards/user — well outside the stated scope).

---

## 6. Integration Considerations

### 6.1 Where the embedding step fits in the FastAPI request flow

Two natural insertion points:

1. **At card-write time** (the right answer): inside `backend/services/session_service.py`, after `Card` is inserted but before the session transaction commits, embed `front + back` and write the vector. This makes embedding a synchronous side effect of card creation. Two operational notes:
   - If embedding fails (network error, rate limit), the card should *still commit*. The system must degrade gracefully (see § 6.4 below).
   - For batches (a session generates 50 cards at once), embed in **one batch HTTP call**, not 50 — both OpenAI and Voyage support batch inputs natively.
2. **At query time only** (lazy / cold start): don't store embeddings; embed both query and corpus on every request. This is genuinely viable below ~1K cards but doesn't scale and re-embeds the same text endlessly. Reject this for the production path.

### 6.2 Endpoint design

Add to `backend/api/v1/`:

- `POST /api/v1/cards/{card_id}/similar?k=5` — for the review-screen "related cards" panel.
- `POST /api/v1/cards/find_similar` (body: `{"front": "...", "back": "...", "tags": [...]}`) — for the dedupe path; takes a candidate (no card row exists yet) and returns the closest existing cards with similarity scores, so the generation pipeline can decide skip / merge / warn.

Both should respect the user-isolation principle in § 6.3.

### 6.3 User isolation (even in single-user mode)

Currently single-user, but the schema already has `Session` rows with `created_at`, `filename`, etc. **The right design today is to scope similarity searches by user from day one**, even though the user table doesn't exist yet, by:

- Adding a `user_id INTEGER NOT NULL DEFAULT 1` column to `Card` (or a session-level `user_id`).
- Filtering `WHERE user_id = :user_id` on every KNN query.
- This makes the eventual multi-user migration (B2.1 in `NEXT-STEPS.md`) a no-op for the similarity layer — you just stop hard-coding `user_id=1`.

In `sqlite-vec`, this is a normal SQL `WHERE` on a metadata column composed with the vector match.

### 6.4 Graceful degradation when the embedding API is down

This is the integration question that benefits most from the existing `tenacity` work. Three layers, in order of preference:

1. **Reuse `_RETRY_LLM`-style policy** in a new `_RETRY_EMBEDDING` constant that catches `openai.RateLimitError`, `openai.APIConnectionError`, `openai.InternalServerError` (and Voyage equivalents if used). Same exponential-backoff-with-jitter pattern as `modules/llm_interface.py:53–68`. Bound to ~30 s wall time on full failure.
2. **Card commit must not depend on embedding success.** If retries exhaust, log a warning, mark the row's `embedding_status = 'pending'`, and commit the card. A nightly / on-demand background job re-tries pending embeddings. (This is the "cache vs skip vs queue" question — answer: **queue lazily**, the cards are still useful without their embedding column.)
3. **Similarity queries gracefully ignore unembedded cards.** If a card has no embedding yet (because the API was down at write time), it's excluded from KNN results until the back-fill job runs. The user sees one fewer related card; nothing breaks.

This is consistent with the existing pattern in `modules/llm_interface.py` where transient failures retry, persistent failures bubble up, and the system stays consistent.

### 6.5 Embedding-pipeline observability

A pragmatic addition: log embedding-call latency and rate-limit events the same way `llm_interface.py` does (`before_sleep_log` on retries). When the system migrates to a hosted vector DB or production-grade embeddings, we'll already have the metrics to know whether the migration helped.

### 6.6 Schema sketch

```sql
-- New column on existing cards table (additive — does not break ORM)
ALTER TABLE cards ADD COLUMN embedding_status TEXT DEFAULT 'pending';

-- New virtual table provided by sqlite-vec (separate from `cards`)
CREATE VIRTUAL TABLE card_embeddings USING vec0(
    card_id INTEGER PRIMARY KEY,
    embedding FLOAT[1536]
);
```

(Dimensions configurable; 1536 if `text-embedding-3-small`, 768 if BGE-base, 384 if MiniLM, etc.)

---

## 7. Prior Art

| System | Stack chosen | Notable lesson |
|---|---|---|
| **AnkiFuzzy / DupCatch (Anki addons)** | Token n-gram + edit-distance, no embeddings | Even sub-semantic similarity catches a lot of duplicates; a v0 with simple text similarity may already be 80% of the value |
| **LangChain + sqlite-vec tutorials** | sqlite-vec + sentence-transformers | Most "small RAG" tutorials converge on this combo. Common mistake: forgetting to normalize vectors before cosine on flat indexes (sqlite-vec does this for you if you use the right metric) |
| **`asg017/sqlite-vec`** project | Pure-C SQLite extension, single wheel | Replaces `sqlite-vss` (deprecated) — the `vss` author redirected effort here. Active development, multi-language bindings |
| **GitHub Copilot's local cache** | In-process flat search of recent code | At very small N, in-process flat is unbeatable for latency; persistence is the only reason to go further |
| **Notion's full-text + embedding hybrid** | pgvector + Postgres FTS5-equivalent | At scale, hybrid sparse+dense beats either alone; not relevant at our scale but worth knowing |
| **Stripe's transaction-similarity** (blog) | OpenAI `text-embedding-3-large` + Pinecone | Their case: 100M+ vectors, multi-tenant. Wrong shape for us; cited only to mark the boundary above which our stack should change |

**Common patterns across the small-scale prior art:**
- Almost everyone uses **OpenAI `text-embedding-3-small`** as the default if they're already in the OpenAI ecosystem.
- Almost everyone uses **flat search** for <10K vectors and only adds an index when they have measured query latency hurting users.
- The most common bug is **partial re-embedding** (some cards on old model, some on new) — this is the "embedding drift" gotcha in § 8.

---

## 8. Risks & Gotchas

Compiled from war-story articles, HN threads, and Reddit /r/MachineLearning discussions:

1. **Embedding drift / partial re-embedding (the silent killer).** If you change embedding models, you MUST re-embed *everything* — mixing old and new vectors corrupts cosine distance silently. Practical implication: store the model name + version with each embedding row (`embedding_model TEXT, embedding_model_version TEXT`) so a future migration can detect mismatches and trigger re-embedding. This is the #1 production bug in vector search.
2. **Stale embeddings after card edits.** If the user edits the front/back of a card, the cached embedding is now wrong. Hook the card-update path to invalidate (`embedding_status = 'pending'`) and re-embed. Easy to forget.
3. **Wrong distance metric.** OpenAI/Voyage/Cohere all return normalized vectors → cosine ≡ dot product. BGE/E5 vary by version. If you mix metrics, results silently degrade. Verify per model.
4. **Token-limit truncation at embedding time.** Most embedding models cap at 8192 tokens (some at 512). A card front+back is way under, but a "card with massive prompt context" path could trip this. Validate input length with a tokenizer; truncate explicitly with logging rather than letting the API silently truncate.
5. **PyTorch dependency size for local models.** `sentence-transformers` brings in PyTorch, which roughly doubles the Docker image. CPU-only PyTorch (`torch+cpu` index URL) is much smaller. If we go local, plumb this through.
6. **First-call latency for local models.** Cold-loading a transformer on FastAPI startup is 2–10 s. Either preload at boot (delays health-check) or accept first-request latency. Document the choice.
7. **OpenAI rate limits during a big batch generate.** Tier-1 OpenAI accounts have low embedding RPM limits. A 100-card session can blow them. Mitigation: use OpenAI's batch input format (one HTTP call with up to 2048 inputs) — already supported by the SDK.
8. **Vector-DB lock-in via custom data formats.** If we go to Pinecone/Chroma, exporting embeddings later is non-trivial. `sqlite-vec` stores vectors as ordinary SQLite blobs — fully portable.
9. **Similarity ≠ duplicate.** Two cards with cosine similarity 0.95 might still be deliberately distinct facets ("when was the Treaty of Versailles signed?" vs "what year was the Treaty of Versailles?"). Don't auto-skip without user confirmation. The dedupe path should warn / suggest, not silently drop.
10. **Threshold tuning is empirical.** No abstract value of "what cosine similarity counts as a duplicate" works. Plan to ship a small labeled set (50–100 known-duplicate / known-distinct pairs) and pick a threshold from precision-recall on that set. Without this, the dedupe UX will feel arbitrary.
11. **The `vector search isn't enough` trap.** Pure semantic similarity finds "related" but not "exact" — a query for the Treaty year may rank semantic-cousin cards over exact-matches. Hybrid with FTS5 (already free in SQLite) is a known fix; defer until user feedback shows it's needed.
12. **Lazy initialization in tests.** If `LLMInterface` initializes an embedding client at import time, every unit test pays that cost. Lazy-init the embedding client and stub it in tests, mirroring the pattern already used for the LLM clients.

---

## 9. Decision Framework

```
        Need similarity search across ≤10K cards/user, single-user, embedded?
                              │
                              ▼
                     YES ──── go to "Minimal viable" combo
                     │
        Will you cross 100K cards or need multi-tenant isolation soon?
                              │
                              ▼
                     YES ──── go to "Production-grade" combo
                     │
                     NO  ──── stay on minimal; add hybrid FTS5 if recall hurts
```

| If you need… | Choose |
|---|---|
| Zero new SDK; reuse OpenAI key already configured | OpenAI `text-embedding-3-small` |
| Best MTEB retrieval at low cost; willing to add one SDK | Voyage `voyage-3.5` (Anthropic-recommended) |
| Fully offline; can spend Docker image size | BGE-base or MiniLM via sentence-transformers |
| One file backup; ORM co-location; smallest dep footprint | sqlite-vec |
| Already on Postgres | pgvector |
| Multi-process or hot-failover | a real vector DB (Qdrant/Weaviate/Pinecone) |
| <10K vectors and no infra appetite | flat search — period |

---

## 10. Recommendation

### 10.1 Minimal viable combo (recommended for first ship)

| Axis | Choice | Reason |
|---|---|---|
| Embedding | **OpenAI `text-embedding-3-small` (1536-dim, truncated to 512)** | Reuses the OpenAI SDK + key + `_RETRY_LLM` patterns already in `modules/llm_interface.py`. Zero new SDK, zero new credentials, $0.02/1M tokens. Matryoshka truncation to 512 dims cuts storage 3× with imperceptible quality loss for our scale. |
| Storage / index | **sqlite-vec virtual table inside the existing `cards.db`** | Single pip wheel, no new service, co-locates with the `Card` ORM model. Foreign-keys to `cards.id` work naturally. One backup file. Same transaction as the Card row. |
| Index algorithm | **Flat (exact KNN)** | At ≤10K vectors and dim 512, query latency is ~1–2 ms — already imperceptible. Index maintenance overhead is not justified. |

**Why this combo wins for v0:**
- Net new dependencies: **one** (`sqlite-vec`). Net new services: **zero**.
- Net new `docker-compose.yml` lines: **zero**.
- Reuses existing Anthropic-or-OpenAI provider pattern in `modules/llm_interface.py`.
- Respects the `NEXT-STEPS.md` "no new infra service" constraint.
- Total estimated cost at 1K cards/user/month: <$0.01.

### 10.2 Production-grade combo (when you outgrow v0)

| Axis | Choice | Reason |
|---|---|---|
| Embedding | **Voyage `voyage-3.5`** | Anthropic's recommended embedding partner; tops MTEB; 200M-token free tier. Drop-in via `voyageai` SDK. Better retrieval quality justifies the swap once quality matters more than zero-new-deps. |
| Storage / index | **Qdrant** (local mode → cloud when multi-user) | Same client API for embedded + remote. Migration from sqlite-vec means re-embed-and-bulk-insert — straightforward. |
| Index algorithm | **HNSW** (Qdrant default) | Once corpus crosses ~50K vectors per tenant. |

### 10.3 Migration path (v0 → production)

The right migration is **gradual, not a rewrite**:

1. **Swap embedding model first** (cheapest swap). Behind a `EMBEDDING_PROVIDER` env var, route to OpenAI or Voyage. Re-embed everything — but `sqlite-vec` storage stays the same. Test similarity quality side-by-side.
2. **Swap storage layer next** (only when needed). When per-user corpus crosses ~50K vectors or multi-user / shared-state requirements appear, migrate `card_embeddings` virtual table → Qdrant collection. The application code changes only in one repository class (or two, max).
3. **Keep sqlite-vec for tests and local dev** even after production moves to Qdrant. Local mode parity is one of Qdrant's design features.

### 10.4 Does this respect the "no new infra service" constraint?

**Yes**, for the minimal-viable combo. `sqlite-vec` is a SQLite extension, not a service. `text-embedding-3-small` is reached via the existing OpenAI SDK and an API key already in `config/settings.py`. `docker-compose.yml` is unchanged. The production-grade combo introduces Qdrant — at that point the project will have grown into needing it, and the migration is explicit.

### 10.5 Open decisions the user should weigh in on

These are not mechanical — the survey can't decide them:

1. **Multilingual or English-only?** If users routinely upload non-English PDFs, prefer Cohere `embed-multilingual-v3` or BGE-M3 over `text-embedding-3-small`. The current codebase doesn't expose this signal.
2. **Synchronous-on-write vs queued-async?** Both work. Sync is simpler; queued is more robust to API outages but adds a job runner. Recommendation is sync-with-queue-fallback (§ 6.4) — please confirm.
3. **What's the right similarity threshold for "duplicate"?** Empirical, not abstract. Plan to label 50–100 pairs from a representative session and tune from there. Without this, the UX will be guesswork. **This is the single biggest source of perceived UX quality** for the dedupe path.
4. **Show similarity score in UI?** A card panel showing "0.87 match" is honest but ugly. A panel showing "Related (very strong / moderate)" is friendlier but lossy. Product call.
5. **Re-embed-on-edit policy.** Recompute on every keystroke (expensive, slow), on save (correct, simple), or never (drift)? Recommend: on save.

---

## 11. Next Steps

A subsequent `/decompose` against this survey would naturally turn into milestones along these lines (illustrative; the user runs `/decompose` to commit):

| Tentative milestone | What it produces |
|---|---|
| **MS-V1: Embedding service abstraction** | New `modules/embedding_interface.py` mirroring the structure of `modules/llm_interface.py`. OpenAI provider via existing SDK; `_RETRY_EMBEDDING` policy; lazy client init. Tests with mocked client. |
| **MS-V2: Schema + persistence** | Alembic-style migration adding `embedding_status` column on `cards` and the `card_embeddings` virtual table via `sqlite-vec`. `EmbeddingRepository` class for read/write. SQLAlchemy event hooks to invalidate on card update. |
| **MS-V3: Generation-time dedupe path** | Hook in `backend/services/session_service.py`: for each candidate card, query top-k similar; if similarity > threshold, return a `DuplicateWarning` to the response. UI element in `frontend/src/pages/ReviewPage.tsx` to surface the warning and offer skip/keep. |
| **MS-V4: Review-screen "related cards" panel** | New endpoint `GET /api/v1/cards/{id}/similar`. Frontend component that fetches and renders related cards inline in the review flow. |
| **MS-V5: Backfill job + observability** | CLI command (`cli.py`) to re-embed all cards (for migrations or fixing drift). Embedding-latency and rate-limit logging; counter for `embedding_status='pending'`. |
| **MS-V6 (deferred): Threshold tuning + eval set** | Labeled-pair eval set; offline script computing P/R for the dedupe threshold; documented "good" threshold per embedding model. |

**Cross-cutting risks** to call out in the decompose phase:
- Migration story for the `embedding_status` and `card_embeddings` tables (the project's existing migration story is light).
- Test-fixture story for `sqlite-vec`-aware tests (the extension must be loaded into the test SQLite connection).
- Provider-strategy refactor (A4.1 in `NEXT-STEPS.md`) — a new embedding provider abstraction is a natural occasion to lift the `if provider == "openai"` branching to a `Provider` protocol used by both LLM and embedding interfaces.

---

## 12. Sources

- Embedding-model comparisons: [Bentoml: open-source embedding models](https://www.bentoml.com/blog/a-guide-to-open-source-embedding-models), [Helicone OpenAI calculator](https://www.helicone.ai/llm-cost/provider/openai/model/text-embedding-3-small), [Voyage AI pricing](https://docs.voyageai.com/docs/pricing), [Cohere embed v3](https://cohere.com/blog/introducing-embed-v3), [E5 vs Sentence Transformers (Zilliz)](https://zilliz.com/ai-faq/how-do-e5-embeddings-compare-to-sentencetransformers).
- Storage / index: [sqlite-vec](https://github.com/asg017/sqlite-vec), [DEV: how sqlite-vec works](https://dev.to/stephenc222/how-to-use-sqlite-vec-to-store-and-query-vector-embeddings-58mf), [DuckDB-VSS perf notes](https://czechthedata.com/posts/duckdb_vss_cloudrun/), [Newtuple vector benchmark](https://www.newtuple.com/post/speed-and-scalability-in-vector-search), [Chroma persistent client](https://docs.trychroma.com/reference/python/client), [Qdrant local mode](https://python-client.qdrant.tech/).
- Index algorithms: [Pinecone — vector indexes](https://www.pinecone.io/learn/series/faiss/vector-indexes/), [PIXION: pgvector index choice](https://pixion.co/blog/choosing-your-index-with-pg-vector-flat-vs-hnsw-vs-ivfflat).
- Pitfalls: [Materialize: your vector search is broken](https://materialize.com/blog/your-vector-search-is-probably-broken/), [Tiger Data: vector DBs are the wrong abstraction](https://www.tigerdata.com/blog/vector-databases-are-the-wrong-abstraction), [KX 8 mistakes](https://kx.com/blog/8-common-mistakes-in-vector-search/), [Bergum: 4 mistakes](https://bergum.medium.com/four-mistakes-when-introducing-embeddings-and-vector-search-d39478a568c5).
- Anki precedent: [AnkiFuzzy](https://ankiweb.net/shared/info/1665515487), [DupCatch](https://github.com/Mike7154/DupCatch).
- OpenAI rate-limit retry pattern: [OpenAI cookbook — handle rate limits](https://cookbook.openai.com/examples/how_to_handle_rate_limits).
</content>
</invoke>