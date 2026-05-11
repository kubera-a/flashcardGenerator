# RAG v1 — Locked Decisions

**Status:** Locked 2026-05-11. Consolidates `BRAINSTORM-V2.md` and the 3 parallel surveys (`SURVEY-rag-streaming.md`, `SURVEY-rag-embedding-index.md`, `SURVEY-rag-citations.md`). These are the inputs to `/decompose`.

If a decision changes after this document is locked, update it in a new commit (don't silently drift) — the prior FINAL-CRITIQUE flagged ADR-vs-code drift as the loop's #1 process gap, and the same discipline applies here.

---

## 1. Scope (from BRAINSTORM-V2)

V1 ships **RAG over uploaded PDFs** with two surfaces (per-card Explain, standalone Ask Library) and a "Find related papers" button on cards. Zotero, concept-extraction, and inter-paper graph visualization are **deferred to v1.5**.

Latency budget for Explain:
- **TTFT:** ≤ 2.0s p50, ≤ 2.5s p95
- **Full response:** ≤ 5s for a 200-word answer
- **Retrieval k:** 3 chunks for Explain (single paper), 8 for Ask Library (multi-paper)

---

## 2. Locked decisions per axis

### 2.1 Streaming protocol

| Axis | Decision | Source |
|---|---|---|
| Transport | **Server-Sent Events** via `fastapi.sse.EventSourceResponse` (FastAPI 0.135+; falls back to `sse-starlette` if upgrade blocked) | SURVEY-rag-streaming §Axis A |
| Retry composition | **Pre-stream retry only** via `_RETRY_LLM`. Mid-stream errors surface to UI; user clicks "Regenerate" to retry. Classify Anthropic mid-stream errors via `exc.body['error']['type']` (SDK bug: status is 200) | SURVEY-rag-streaming §Axis B |
| Frontend consumer | **`@microsoft/fetch-event-source`** for the streaming consumer (supports POST + custom headers, unlike native `EventSource`). Keep TanStack Query for non-streaming siblings | SURVEY-rag-streaming §Axis C |
| Response-shape strategy | **Two endpoints** — `POST /rag/query` (JSON) ships in R2, `POST /rag/query/stream` (SSE) ships in R3. Same body schema. Cleaner OpenAPI than Accept-header branching | SURVEY-rag-streaming §Axis D |

### 2.2 Embedding model + vector index

| Axis | Decision | Source |
|---|---|---|
| Embedding model | **`openai.text-embedding-3-small`** at full **1536 dims** (do NOT truncate to 512 — prior `SURVEY.md` was wrong for the RAG-query case). Gap to `-large`: 3.7% on MTEB retrieval, under the user's 15% threshold | SURVEY-rag-embedding-index §Axis A |
| Vector index (V1, ≤50K chunks) | **`sqlite-vec` flat KNN, float32**, co-located in `cards.db` | SURVEY-rag-embedding-index §Axis B |
| Vector index (50K–250K) | **Binary quantization** with 3× rescore in a `vec0_bit` companion table, behind `EMBEDDING_CONFIG.use_bit_quantization` flag — preserves 98.47% recall@10 | SURVEY-rag-embedding-index §Axis B |
| Vector index (>250K) | **Migrate** to libsql DiskANN / DuckDB-VSS HNSW / Qdrant local. **NOT V1 scope.** sqlite-vec HNSW is not GA in 0.1.9 as of March 2026 | SURVEY-rag-embedding-index §Axis B |
| Lifecycle | `embedding_model_version` column on `Chunk`; synchronous embed-on-ingest with `embedding_status='pending'` fallback for API failures + cron backfill | SURVEY-rag-embedding-index §Axis C |
| Multilingual (v1 = English only) | **OAI text-embedding-3-small is English-strong**, mediocre cross-lingual. Swap to **Voyage-3.5** when Zotero brings non-English papers in v1.5 (clean re-embed, no architecture change) | SURVEY-rag-embedding-index §Axis D |

### 2.3 Citation grounding

| Axis | Decision | Source |
|---|---|---|
| Emission pattern | **A1 — structured JSON output** with `{answer: str, citations: [{chunk_id, paper_id, page, quote}, ...]}`. Streamable via partial-JSON parser on the answer field, with citations finalized at end-of-stream | SURVEY-rag-citations §Axis A |
| Validation | Server post-validates every `citation.chunk_id` is in the retrieved set. Fail-fast on miss. Optional v1.5: semantic similarity check between claim sentence and cited chunk | SURVEY-rag-citations §Axis B |
| Frontend rendering | Inline chips below the answer (Flow 1 Explain). Footnote-style at the bottom (Flow 2 Ask Library). Click a chip → expandable passage view in a side-panel | SURVEY-rag-citations §Axis C |
| Streaming compatibility | Stream `answer` text, finalize `citations` as a final SSE event with type `citations` | SURVEY-rag-citations §Axis D |
| Dual-provider | A1 works for both OpenAI and Anthropic. **Anthropic's native citations API (A3)** is incompatible with structured outputs in the same call — deferred to v1.5 as an opportunistic optimization when `provider=anthropic` AND hallucinations are reported | SURVEY-rag-citations §Axes A, E |

---

## 3. Schema decisions (locked from BRAINSTORM-V2 + integration critique)

Every new table gets `user_id INTEGER NOT NULL DEFAULT 1` from day one (technical critic's position-taken).

### New tables (R0)

```sql
CREATE TABLE papers (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL DEFAULT 1,
    title TEXT NOT NULL,
    authors TEXT,            -- comma-separated or JSON array
    year INTEGER,
    source TEXT NOT NULL,    -- 'upload' | 'bib' | 'manual' (R1 shipped); 'zotero' reserved for v1.5
    source_metadata TEXT,    -- JSON: original filename, bib raw, zotero key
    file_path TEXT,          -- nullable for metadata-only papers
    source_session_id INTEGER REFERENCES sessions(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE chunks (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL DEFAULT 1,
    paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    text TEXT NOT NULL,
    page_start INTEGER,
    page_end INTEGER,
    token_count INTEGER,
    embedding_model_version TEXT NOT NULL,
    embedding_status TEXT NOT NULL DEFAULT 'pending',  -- 'pending' | 'ready' | 'failed'
    created_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE chunk_embeddings USING vec0(
    chunk_id INTEGER PRIMARY KEY,
    embedding float[1536]
);
```

`Session` table is unchanged. `Papers.source_session_id` is a nullable FK — when a card-gen session uploads a paper, both records exist; deleting either does not destroy the other.

### Deferred tables (v1.5+)

`concepts`, `concept_chunks`, `concept_cards`, `zotero_sync_state` — all out of v1 scope.

---

## 4. Configuration changes

`config/settings.py` extensions (R0):

```python
# Parallel to LLM_CONFIG; do NOT extend LLM_CONFIG
EMBEDDING_CONFIG = {
    "openai": {
        "default_model": os.getenv("OPENAI_EMBEDDING_MODEL", "text-embedding-3-small"),
        "dimensions": int(os.getenv("OPENAI_EMBEDDING_DIMENSIONS", "1536")),
    },
    # Voyage stubbed for v1.5
    # "voyage": {"default_model": "voyage-3.5", "dimensions": 1024},
}

EMBEDDING_REQUEST_TIMEOUT_SECONDS = float(os.getenv("EMBEDDING_REQUEST_TIMEOUT_SECONDS", "60.0"))
EMBEDDING_CONNECT_TIMEOUT_SECONDS = float(os.getenv("EMBEDDING_CONNECT_TIMEOUT_SECONDS", "5.0"))

# Bit quantization escape hatch for 50K-250K corpora (off by default)
USE_BIT_QUANTIZATION = os.getenv("USE_BIT_QUANTIZATION", "false").lower() == "true"
```

---

## 5. Endpoint inventory (R0-R4)

| Endpoint | Method | Body | Returns | Milestone |
|---|---|---|---|---|
| `/api/v1/papers` | POST | `multipart/form-data` (file) OR `application/json` (metadata-only) | Paper JSON | R1 |
| `/api/v1/papers` | GET | (query params: page, search, source, sort) | Paginated list | R1 |
| `/api/v1/papers/{id}` | GET | — | Paper + chunks summary | R1 |
| `/api/v1/papers/{id}` | DELETE | — | 204 | R1 |
| `/api/v1/papers/{id}/chunks` | GET | — | Chunks list with page refs | R1 |
| `/api/v1/rag/query` | POST | `{query, paper_id?, top_k?}` | `{answer, citations}` JSON (non-streaming) | R2 |
| `/api/v1/rag/query/stream` | POST | same body | SSE stream of token chunks + final citations event | R3 |
| `/api/v1/papers/related` | POST | `{query, top_k?}` | Top papers (no per-chunk detail) | R4 |

---

## 6. Frontend route additions

| Route | Component | Milestone |
|---|---|---|
| `/library` | `LibraryPage` | R1 |
| `/library/:paper_id` | `PaperDetailPage` (optional in R1; deferred to R3 if R1 runs long) | R1 / R3 |
| `/ask` | `AskLibraryPage` | R3 |

ReviewPage gets an "Explain" expansion in R2 + "Find related papers" button in R4 (per-card affordances, not new routes).

---

## 7. Test fixture extensions (from integration critique)

New `tests/conftest.py` fixtures:

| Fixture | What it does | First milestone using it |
|---|---|---|
| `sqlite_vec_engine` | Session-scoped engine with sqlite-vec extension loaded | R0 |
| `mock_embedding_response` | Patches embedding endpoint; returns deterministic vectors | R0 |
| `mock_anthropic_stream` | Async generator yielding token chunks for streaming tests | R0 |
| `tmp_paper` | Creates a Paper + chunks + embeddings in tmp_path | R1 |
| `tmp_chunks` | Just chunks (no full Paper) — useful for retrieval unit tests | R1 |
| `golden_corpus` | Small fixture of 10 chunks across 3 papers, with hand-labeled (query, expected_chunk_id) pairs for retrieval-recall tests | R2 |

---

## 8. What this doc deliberately does not decide

- **Sub-component tests for `LLMInterface.stream_generate_completion`** — that's the R0 milestone's plan.
- **Exact wording of the citation-emission prompt template** — R2 implementation.
- **Frontend Library page filtering taxonomy** (by tag, by year, etc.) — R1 implementation.
- **Recall threshold for the golden retrieval test** — R2 implementation will calibrate. SURVEY-embedding-index suggests 70% recall@3 as a starting target.
- **Whether `/library/:paper_id` ships in R1 or R3** — depends on R1 scope; let `/phased-plan-auto` make the call.

---

## 9. Open questions that survived the surveys

These are explicitly tagged for `/decompose` to incorporate as Foundation/Equip items, not blockers:

1. **Hardware-specific sqlite-vec benchmark** — surveys cite Garcia 2024 benchmarks on M1 Mac. The user's hardware may differ. R0 includes a one-shot bench to confirm before R2's latency budget is committed.
2. **Recall@10 calibration on bit-quantization** — Qdrant's 98.47% is on their corpus. R0 includes a 30-50 hand-labeled query/chunk pairs for our corpus before flipping the feature flag.
3. **EventSource browser polyfill** — Safari/iOS have historical quirks; `@microsoft/fetch-event-source` papers over most but worth a smoke test in R3.

---

## 10. Next step

Run `/decompose` against this document. Foundation gate items will be:
1. "Why pre-stream-retry-only is the only sane composition of tenacity + SSE."
2. "Sessions vs. Papers lifecycle and the nullable FK pattern."
3. "Citation-first JSON validation: how the server fail-fasts on hallucinated chunk_ids."

`/decompose` should produce `ROADMAP-RAG.md` covering R0–R4 with deliverables/acceptance per milestone, following the M1–M7 ROADMAP precedent.
