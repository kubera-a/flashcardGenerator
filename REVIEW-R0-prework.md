# Review: R0 — RAG pre-work substrate (streaming LLM, EMBEDDING_CONFIG, sqlite-vec, schema, bench scripts)

## Status
**Phase:** in-progress (spec frozen)
**Started:** 2026-05-11 at `88aa1071359c75e38c901ea16c0eb6fcd255d55b` (merge-base with `main`)
**Completed:** _pending_
**Run mode:** autonomous
**Learning-milestone overlap:** R0 of `ROADMAP-RAG.md` (this is the milestone — explicit autonomous opt-in via the invocation; foundation gate items are pre-checked under the autonomous convention noted in `RAG-DECISIONS.md` §10)
**Remote:** `git@github.com:kubera-a/flashcardGenerator.git`

---

## 1. Motivation

The `flashcardGenerator` repository ships RAG v1 in five staged milestones (R0–R4) per [ROADMAP-RAG.md](https://github.com/kubera-a/flashcardGenerator/blob/88aa1071359c75e38c901ea16c0eb6fcd255d55b/ROADMAP-RAG.md). R0 is deliberately a substrate milestone: it lands the four pieces of foundation that don't make sense to bundle into any one feature milestone — a streaming variant on `LLMInterface`, an `EMBEDDING_CONFIG` parallel to `LLM_CONFIG`, the `sqlite-vec` extension and the `papers`/`chunks`/`chunk_embeddings` schema, plus the test fixtures and one-shot benchmark scripts that the surveys flagged as open questions. R0 ships **nothing user-facing**.

The cost of skipping R0 is paid four times: R1 needs the schema to write embeddings, R2 needs the embedding interface and sqlite-vec to retrieve, R3 needs the streaming method to wire over SSE, and R4 needs the bit-quantization toggle and the bench scripts to validate the latency-vs-recall trade-off. Bundling any of those into a feature milestone forces the feature work to also carry the substrate cost, and the FINAL-CRITIQUE flagged that pattern (large milestones that hide substrate work) as one of the loop's #1 process gaps. Foundation-first means the substrate is reviewed in isolation, and feature milestones are smaller and more reviewable.

The decisions implemented here are locked in [RAG-DECISIONS.md](https://github.com/kubera-a/flashcardGenerator/blob/88aa1071359c75e38c901ea16c0eb6fcd255d55b/RAG-DECISIONS.md): pre-stream-retry-only via `_RETRY_LLM` (§2.1), `openai.text-embedding-3-small` at full 1536 dims (§2.2), `sqlite-vec` flat KNN with bit-quantization escape hatch behind `USE_BIT_QUANTIZATION` (§2.2), the verbatim schema with `user_id INTEGER NOT NULL DEFAULT 1` (§3), the parallel `EMBEDDING_CONFIG` (§4), and the three fixtures `sqlite_vec_engine` / `mock_embedding_response` / `mock_anthropic_stream` (§7). R0 wires those decisions into code; no decision is re-litigated.

## 2. Goals & non-goals

**Goals:**
- Add `LLMInterface.stream_generate_completion(...)` for both Anthropic and OpenAI providers as an async generator, with pre-stream errors retried via `_RETRY_LLM` and mid-stream errors surfaced (NOT retried, documented in docstring).
- Add `EMBEDDING_CONFIG` in `config/settings.py` **parallel to** `LLM_CONFIG` (do NOT extend `LLM_CONFIG`), defaulting to `text-embedding-3-small` at 1536 dims, with new env vars and `.env.template` documentation.
- Add a thin `EmbeddingInterface` class in `modules/embedding_interface.py` (single `embed(texts)` method).
- Wire `sqlite-vec` extension loading into `backend/db/database.py` via a SQLAlchemy `connect` event listener and add `sqlite-vec` + `numpy` to `pyproject.toml`.
- Add `Paper` and `Chunk` SQLAlchemy ORM models in `backend/db/models.py` matching `RAG-DECISIONS.md` §3 verbatim, plus a `chunk_embeddings` `vec0` virtual table at `[1536]` dims created idempotently in `init_db()`.
- Add three new test fixtures in `tests/conftest.py`: `sqlite_vec_engine`, `mock_embedding_response`, `mock_anthropic_stream`, plus `tmp_paper` (creates a Paper + chunks).
- Add two bench scripts in `scripts/`: `bench_sqlite_vec.py` (flat-KNN p50/p95) and `bench_bit_quantization.py` (bit-quantization recall@10 vs float baseline).
- Generate this `REVIEW-R0-prework.md` summarising the run.

**Non-goals:**
- No SSE/`EventSourceResponse` wiring (R3 territory) — `stream_generate_completion` exists on `LLMInterface` but is not exposed via any HTTP route.
- No actual embedding-on-ingest path — `EmbeddingInterface` exists but isn't called from any service (R1).
- No retrieval, no RAG endpoint, no prompt template — R2 territory.
- No Alembic migration — schema migration remains in `backend/db/database.py` per the locked R0 decision (`ROADMAP-RAG.md` line 48).
- No frontend changes whatsoever — R0 is backend-only.
- Bench scripts are **dev tools**, gated by `if __name__ == "__main__":` so they never run under pytest.
- Existing `_call_openai` / `_call_anthropic` synchronous paths are untouched (no regression in M1-M7 acceptance).

## 3. Pre-execution spec  [FROZEN at `88aa107` on 2026-05-11]

The skill's internally-drafted phased plan, frozen at run start. This is what was committed to before any code was written.

### Phase 1: Streaming `LLMInterface.stream_generate_completion`
**Goal:** Add an async generator method on `LLMInterface` that streams token chunks from both Anthropic and OpenAI, with pre-stream-retry-only contract documented.
**Files:**
- `modules/llm_interface.py` (modify — add `_async_anthropic_client` / `_async_openai_client` properties + three new methods)
- `tests/test_llm_interface_streaming.py` (new — async tests for happy-path streaming, pre-stream-retry, mid-stream-error-no-retry, for both providers)
**Verify:** `.venv/bin/python -m pytest tests/test_llm_interface_streaming.py -q`
**Acceptance:**
- [ ] `stream_generate_completion` exists as an async generator on `LLMInterface`.
- [ ] Docstring documents: pre-stream errors retried via `_RETRY_LLM`; mid-stream errors surface to caller (NOT retried); Anthropic mid-stream errors classified via `exc.body['error']['type']`.
- [ ] Happy-path streaming test passes for both providers.
- [ ] Pre-stream rate-limit-then-success test passes for both providers (proves retry kicks in).
- [ ] Mid-stream error surfaces to caller for both providers (proves no retry).

### Phase 2: `EMBEDDING_CONFIG` + `EmbeddingInterface`
**Goal:** Add a parallel embedding configuration block and a thin client interface, mirroring the `LLM_CONFIG` + `LLMInterface` pattern.
**Files:**
- `config/settings.py` (modify — add `EMBEDDING_CONFIG`, timeout settings, `USE_BIT_QUANTIZATION` flag)
- `modules/embedding_interface.py` (new — `EmbeddingInterface` class with `embed(texts: list[str]) -> list[list[float]]`)
- `.env.template` (modify — document new env vars)
- `tests/test_embedding_interface.py` (new — init, embed, timeout-honored, SDK errors propagate)
**Verify:** `.venv/bin/python -m pytest tests/test_embedding_interface.py -q`
**Acceptance:**
- [ ] `EMBEDDING_CONFIG` is importable from `config.settings` with the `openai` stanza at 1536 dims.
- [ ] `EMBEDDING_REQUEST_TIMEOUT_SECONDS`, `EMBEDDING_CONNECT_TIMEOUT_SECONDS`, `USE_BIT_QUANTIZATION` are importable from `config.settings`.
- [ ] `EmbeddingInterface.embed([...])` calls `client.embeddings.create(...)` and returns a list of float lists.
- [ ] Voyage stanza is commented-stubbed for v1.5.
- [ ] `.env.template` documents the new env vars.

### Phase 3: `sqlite-vec` extension + smoke test
**Goal:** Wire the `sqlite-vec` extension into engine creation via a SQLAlchemy `connect` event listener, add a session-scoped pytest fixture, and prove a trivial flat-KNN query works.
**Files:**
- `pyproject.toml` (modify — add `sqlite-vec`, `numpy`)
- `backend/db/database.py` (modify — attach `connect` listener to load the extension)
- `tests/conftest.py` (modify — add `sqlite_vec_engine` session-scoped fixture)
- `tests/test_sqlite_vec.py` (new — smoke test: insert 10 vectors, run KNN, assert top-1)
**Verify:** `.venv/bin/python -m pytest tests/test_sqlite_vec.py -q`
**Acceptance:**
- [ ] `sqlite-vec` installed in venv; `import sqlite_vec` works.
- [ ] `backend/db/database.py` engine creation loads the extension on every connection.
- [ ] `sqlite_vec_engine` fixture is session-scoped and yields an engine with the extension already loaded.
- [ ] Smoke test creates a `vec0` virtual table at `embedding float[4]`, inserts 10 vectors, queries top-3, asserts the top-1 matches the seed.

### Phase 4: `Paper` + `Chunk` ORM models + idempotent `chunk_embeddings` virtual table
**Goal:** Add the new SQLAlchemy ORM models matching the locked schema, and create the `chunk_embeddings` `vec0` virtual table idempotently inside `init_db()`.
**Files:**
- `backend/db/models.py` (modify — add `Paper`, `Chunk` classes)
- `backend/db/database.py` (modify — extend `init_db()` to `CREATE VIRTUAL TABLE IF NOT EXISTS chunk_embeddings USING vec0(chunk_id INTEGER PRIMARY KEY, embedding float[1536])`)
- `tests/test_rag_schema.py` (new — model attrs, FKs, idempotence on fresh + existing DB)
**Verify:** `.venv/bin/python -m pytest tests/test_rag_schema.py -q`
**Acceptance:**
- [ ] `Paper.user_id` is `NOT NULL DEFAULT 1`; `Paper.source_session_id` is nullable FK to `sessions.id` with `ON DELETE SET NULL`.
- [ ] `Chunk.user_id` is `NOT NULL DEFAULT 1`; `Chunk.paper_id` is `NOT NULL FK` to `papers.id` with `ON DELETE CASCADE`.
- [ ] `Chunk.embedding_model_version` is `NOT NULL`, `embedding_status` defaults to `'pending'`.
- [ ] `init_db()` creates `chunk_embeddings` virtual table at 1536 dims; running twice is a no-op (idempotent).
- [ ] Running `init_db()` on a DB with existing `sessions` / `cards` rows does not break them.

### Phase 5: Test fixtures + bench scripts
**Goal:** Land the remaining R0 fixtures and the two one-shot bench scripts answering `RAG-DECISIONS.md` §9 open questions.
**Files:**
- `tests/conftest.py` (modify — add `mock_embedding_response`, `mock_anthropic_stream`, `tmp_paper`)
- `tests/test_rag_fixtures.py` (new — importability + behaviour smoke tests)
- `scripts/bench_sqlite_vec.py` (new — argparse `--n`, flat KNN p50/p95)
- `scripts/bench_bit_quantization.py` (new — recall@10 vs float baseline with 3× rescore)
**Verify:** `.venv/bin/python -m pytest tests/test_rag_fixtures.py -q && .venv/bin/python scripts/bench_sqlite_vec.py --n 1000`
**Acceptance:**
- [ ] `mock_embedding_response` is a fixture importable from `tests/conftest.py`; returns deterministic 1536-dim vectors when used.
- [ ] `mock_anthropic_stream` is an async generator yielding pre-canned text chunks.
- [ ] `tmp_paper` creates a `Paper` row + `Chunk` rows in the test DB.
- [ ] `scripts/bench_sqlite_vec.py --n 10000` runs without error and prints p50/p95 latency numbers.
- [ ] `scripts/bench_bit_quantization.py` runs without error and prints recall@10 + latency ratio.
- [ ] Neither bench script runs under pytest.

## 4. Approach & design patterns

| Pattern | Rationale (one line) | Where it lives |
|---|---|---|
| Async-generator method on a sync-init class | `LLMInterface` stays sync at construction; streaming method is opt-in async, no API break | `modules/llm_interface.py` `stream_generate_completion` |
| Pre-stream retry boundary | Tenacity wraps the request initiation (single `await`); the yielded chunks never cross the retry boundary | `modules/llm_interface.py` `_open_*_stream` |
| Parallel-config (not extension) | `EMBEDDING_CONFIG` is a sibling dict of `LLM_CONFIG`; embedding clients are independent of LLM clients | `config/settings.py` `EMBEDDING_CONFIG` |
| SQLAlchemy `connect` event listener | Runs the extension load once per new connection — no manual `do_engine` calls | `backend/db/database.py` `_load_sqlite_vec_extension` |
| Idempotent migration via `CREATE ... IF NOT EXISTS` | Re-running `init_db()` on an existing DB is a no-op; no Alembic needed for R0 per the locked decision | `backend/db/database.py` `init_db` |
| `user_id NOT NULL DEFAULT 1` everywhere | Forward-compat with v1.5 multi-user; existing single-user installs read `1` transparently | `backend/db/models.py` `Paper`, `Chunk` |

Pattern code blocks land in Section 7 alongside each construct.

## 5. Alternatives considered

#### Async vs. sync streaming on `LLMInterface`

```python
# Rejected — make the streaming method synchronous (yield-based generator)
def stream_generate_completion(self, prompt, system_prompt, **kwargs):
    with self.client.messages.stream(...) as stream:
        for text in stream.text_stream:
            yield text
```

```python
# Chosen — async generator using AsyncAnthropic / AsyncOpenAI
async def stream_generate_completion(self, prompt, system_prompt, **kwargs):
    async with self._async_anthropic.messages.stream(...) as stream:
        async for text in stream.text_stream:
            yield text
```

The rejected sync form would force every caller (most importantly R3's FastAPI SSE route) to bridge sync-iterators into the async event loop with `run_in_threadpool` or `iterate_in_threadpool`, which silently serializes the stream and defeats the purpose. Async-from-the-start aligns with FastAPI's native handler model and avoids the bridging overhead.

#### Extending `LLM_CONFIG` vs. parallel `EMBEDDING_CONFIG`

```python
# Rejected — fold embedding into LLM_CONFIG
LLM_CONFIG = {
    "openai": {
        "model": "gpt-4",
        "temperature": 0,
        "embedding_model": "text-embedding-3-small",  # ← lifecycle mismatch
        "embedding_dimensions": 1536,
    },
    ...
}
```

```python
# Chosen — sibling dict, explicit separation
LLM_CONFIG = {"openai": {"model": ..., "temperature": ...}, ...}

EMBEDDING_CONFIG = {
    "openai": {
        "default_model": os.getenv("OPENAI_EMBEDDING_MODEL", "text-embedding-3-small"),
        "dimensions": int(os.getenv("OPENAI_EMBEDDING_DIMENSIONS", "1536")),
    },
}
```

Embedding models live on a different upgrade cadence than chat models (`text-embedding-3-small` is stable for years; chat models rotate every quarter) and have different params (`dimensions` is meaningless for chat). `RAG-DECISIONS.md` §4 explicitly says "parallel to `LLM_CONFIG`; do NOT extend." Folding them would couple two unrelated lifecycles in a way that complicates the swap-to-Voyage migration planned for v1.5.

#### Manual extension load vs. SQLAlchemy event listener

```python
# Rejected — load on every session checkout
@contextmanager
def get_db_with_vec():
    db = SessionLocal()
    db.execute(text("SELECT load_extension(?)"), [sqlite_vec.loadable_path()])
    yield db
```

```python
# Chosen — connect event listener, once per connection
@event.listens_for(engine, "connect")
def _load_sqlite_vec_extension(dbapi_conn, _):
    dbapi_conn.enable_load_extension(True)
    sqlite_vec.load(dbapi_conn)
    dbapi_conn.enable_load_extension(False)
```

The rejected form loads the extension repeatedly (every request gets a fresh `SELECT load_extension(...)`), forces every caller to use a special-purpose factory, and creates two parallel session-creation paths (one with vec, one without). The chosen form makes the extension a transparent property of the engine — every checkout from `SessionLocal()` already has it loaded.

#### `vec0` virtual table inside ORM vs. raw SQL

```python
# Rejected — try to map vec0 to a Declarative model
class ChunkEmbedding(Base):
    __tablename__ = "chunk_embeddings"
    chunk_id: Mapped[int] = mapped_column(primary_key=True)
    embedding: Mapped[??]  # no SQLAlchemy type for "float[1536]"
```

```python
# Chosen — raw CREATE VIRTUAL TABLE in init_db
def init_db():
    Base.metadata.create_all(bind=engine)
    with engine.connect() as conn:
        conn.execute(text(
            "CREATE VIRTUAL TABLE IF NOT EXISTS chunk_embeddings "
            "USING vec0(chunk_id INTEGER PRIMARY KEY, embedding float[1536])"
        ))
        conn.commit()
```

`vec0` is a virtual-table module — SQLAlchemy's Declarative mapper can't generate the `USING vec0(...)` clause, and an ORM round-trip would block us from using the `MATCH` operator for KNN queries (the whole point). Raw SQL in `init_db()` is the pattern that already exists for the `card_images` migration (see `run_migrations()`).

#### Synchronous embed-on-ingest vs. async queue

```python
# Rejected (for R0; v1.5+) — async-queue every embedding request
async def ingest_paper(file):
    chunks = chunk_paper(file)
    for chunk in chunks:
        await embedding_queue.enqueue(chunk)  # background worker fills in later
```

```python
# Chosen — synchronous embed-on-ingest with status fallback (lands in R1)
def ingest_paper(file):
    chunks = chunk_paper(file)
    embeddings = embedding_interface.embed([c.text for c in chunks])  # batched
    for chunk, emb in zip(chunks, embeddings):
        chunk.embedding_status = "ready" if emb else "pending"
```

Per `RAG-DECISIONS.md` §2.2 and the surveys, async-queue is overkill at v1's scale (≤ 50K chunks/user). OpenAI's batch endpoint compresses 100 calls into one. The `embedding_status='pending'` column (R0 ships it; R1 uses it) is the cron-style backfill escape hatch for API failures. R0 only ships the column and the interface — actual call sites land in R1.

---

## 6. Change manifest

_(Filled during execution.)_

## 7. Per-change breakdown

_(Filled during execution.)_

## 8. Simplification pass

_(Filled after Step 3.5.)_

## 9. Verification log

_(Filled during execution.)_

## 10. Best-practice notes & external docs

_(Filled after execution.)_

## 11. Reviewer findings

_(Filled by independent reviewer subagent in Step 4.)_

## 12. Production deltas & future plans

_(Filled by independent reviewer subagent in Step 4.)_

## 13. Consequences & known follow-ups

_(Filled at end of run.)_

## 14. Appendix

_(Filled at end of run.)_

---

### How to read this document
Section 3 is what we promised. Section 6 is what we delivered. Section 8 is what `/simplify` cleaned up afterwards. Section 11 is what an independent reviewer thinks. Section 12 is the road ahead. Section 13 is what's still outstanding.
