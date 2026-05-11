# Review: R4 — Hardening + Find-related-papers button

## Status
**Phase:** complete (executed at `4cde501` on 2026-05-12)
**Started:** 2026-05-12 at `d2b3ba3` (merge-base against `feature/rag-r3-streaming`)
**Completed:** 2026-05-12 at `4cde501`
**Run mode:** autonomous
**Learning-milestone overlap:** ROADMAP-RAG R4 (final implementation milestone of RAG v1)
**Remote:** `git@github.com:kubera-a/flashcardGenerator.git`

---

## 1. Motivation

R4 closes the RAG v1 arc. The first four milestones (R0–R3) built the substrate (streaming `LLMInterface`, `sqlite-vec` schema), the ingestion + Library page, the citation-validated `/rag/query` endpoint, and the SSE streaming consumer with the Ask Library page. The headline flows (per-card Explain, free-form Ask Library) are now feature-complete and validated by ≥80% coverage plus a golden retrieval fixture. R4 ships the third headline affordance the brainstorm flagged — **Find related papers** — and consolidates the hardening items prior critiques flagged but were deferred to keep R2/R3 scope honest.

The Find-related-papers button is materially simpler than Explain or Ask Library: no new prompt, no streaming, no citation validation. It embeds `card.front + card.back`, runs a cross-library KNN, aggregates per-chunk distances back to the paper level, and returns the top-3 papers. The product UX is a per-card popover that lets the user pivot from "this card came from paper X" to "what else in my library might be relevant?" — closing the inter-paper loop without committing to the full concept-graph viz that BRAINSTORM-V2 deferred to v1.5.

The hardening items (P2–P5) are the price of merging RAG v1 to `main`: confirm embedding timeouts are actually applied to the OpenAI client (not just declared in settings), plumb the `USE_BIT_QUANTIZATION` escape hatch end-to-end so the corpus-growth lever is real rather than aspirational, address the two R3 polish items the cycle-1 review flagged but R3 was too scoped to absorb (AskLibrary JSON fallback parity with ExplainPanel; magic-constant extraction). Each is small in isolation but each is load-bearing for the "what does an honest v1 look like" question.

## 2. Goals & non-goals

**Goals:**
- Ship `POST /api/v1/papers/related` end-to-end (service + endpoint + schemas + tests).
- Ship the per-card **Find related papers** button on the ReviewPage.
- Plumb the `USE_BIT_QUANTIZATION` flag through `init_db` + `rag_service.retrieve`, with tests proving the bit path is taken when the flag is on (flag stays OFF by default).
- Tighten the embedding-timeouts test so the exact `httpx.Timeout` values are pinned.
- Resolve CRITIQUE-r3.md #6 (AskLibrary JSON fallback) and #14 (magic-constant extraction).
- Encoded-URLs audit pass on new RAG endpoints (documented in REVIEW).
- All existing tests still pass; new coverage stays ≥82% on `modules` + `backend`.

**Non-goals:**
- No streaming on the related-papers endpoint (the JSON shape is small, latency is dominated by retrieval — TTFT optimization adds no value here).
- No semantic-similarity citation check (that's still v1.5+).
- No HNSW migration. The bit-quantization toggle is the agreed escape hatch for the 50K-250K range; HNSW is v2 per RAG-DECISIONS §2.2.
- No frontend RelatedPapersChip popover positioning library (a small absolutely-positioned `<div>` is fine for v1; popper.js / floating-ui is v1.5+ when we need anchor-aware placement).
- No Notion / learning-docs touches in this run (main-context handles closeout).

## 3. Pre-execution spec  [FROZEN at `d2b3ba3`]

The skill's internally-drafted phased plan, frozen at run start.

### Phase 1: Find-related-papers backend
**Goal:** Ship `POST /api/v1/papers/related` end-to-end with service + endpoint + schemas + tests.
**Files:**
- `backend/services/rag_service.py` (new `find_related_papers` function)
- `backend/db/schemas.py` (new `RelatedPapersRequest`, `RelatedPaperItem`, `RelatedPapersResponse`)
- `backend/api/v1/papers.py` (new `POST /related` route)
- `tests/services/test_rag_service.py` (3-paper aggregation test, empty corpus, score ordering)
- `tests/api/test_papers.py` (happy path, 422 validation, empty corpus)

**Verify:** `.venv/bin/python -m pytest tests/services/test_rag_service.py tests/api/test_papers.py -q`
**Acceptance:**
- [ ] `find_related_papers` returns top-3 papers ordered by aggregated score
- [ ] One row per `paper_id` (no chunk-level duplicates leaking out)
- [ ] `POST /papers/related` validates query non-empty (422) and top_k in [1, 20] (422)
- [ ] Empty corpus returns empty items list with 200 status

### Phase 2: Embedding timeouts pinned in tests
**Goal:** Tighten the existing init test to verify exact `httpx.Timeout` values.
**Files:**
- `tests/test_embedding_interface.py` (extend `test_init_constructs_openai_client`)
- `modules/embedding_interface.py` (no code change expected — code already correct)

**Verify:** `.venv/bin/python -m pytest tests/test_embedding_interface.py -q`
**Acceptance:**
- [ ] Test asserts captured `timeout` has the exact `EMBEDDING_REQUEST_TIMEOUT_SECONDS` and `EMBEDDING_CONNECT_TIMEOUT_SECONDS` values

### Phase 3: USE_BIT_QUANTIZATION plumbed
**Goal:** End-to-end plumbing of the bit-quantization toggle (init_db creates companion table when on; retrieve routes to it via a 3× rescore).
**Files:**
- `backend/db/database.py` (conditional `chunk_embeddings_bit` virtual table + trigger when flag is on)
- `backend/services/rag_service.py` (new `_use_bit_quantization()` indirection; bit-path branch in `retrieve`)
- `tests/services/test_rag_service.py` (flag-on path verifies bit-table is consulted)
- `tests/test_rag_schema.py` (conditional creation, flag-off no-op)

**Verify:** `.venv/bin/python -m pytest tests/services/test_rag_service.py tests/test_rag_schema.py -q`
**Acceptance:**
- [ ] `init_db` creates `chunk_embeddings_bit` iff `USE_BIT_QUANTIZATION=true`
- [ ] `retrieve` consults bit-table when flag is on (test verifies via SQL spy)
- [ ] Default flag-off path is unchanged
- [ ] Schema dim guard accepts `bit[1536]` (already true in existing code; verified by test)

### Phase 4: R3 deferred polish (CRITIQUE-r3.md #6 + #14)
**Goal:** AskLibrary JSON fallback (parity with ExplainPanel) + magic-constant extraction (backend `rag_constants.py`, frontend `rag-config.ts`).
**Files:**
- `frontend/src/pages/AskLibraryPage.tsx` (JSON fallback path)
- `frontend/src/pages/__tests__/AskLibraryPage.test.tsx` (fallback test)
- `frontend/src/api/rag-config.ts` (new — top_k constants)
- `frontend/src/pages/review/ExplainPanel.tsx` (import constant)
- `backend/services/rag_constants.py` (new — overfetch + top_k constants)
- `backend/services/rag_service.py` (re-export from `rag_constants`)
- `backend/api/v1/rag.py` (import `_MAX_TOP_K` from `rag_constants`)

**Verify:** `.venv/bin/python -m pytest -q && npm --prefix frontend test:run`
**Acceptance:**
- [ ] AskLibraryPage falls back to JSON when stream fails to open
- [ ] Test covers stream-reject → JSON-success path
- [ ] `PAPER_ID_OVERFETCH_MULTIPLIER`, `PAPER_ID_OVERFETCH_MAX`, `_MAX_TOP_K`, `_MIN_TOP_K`, `DEFAULT_TOP_K_SINGLE_PAPER`, `DEFAULT_TOP_K_CROSS_LIBRARY` live in `rag_constants.py`
- [ ] `TOP_K_EXPLAIN`, `TOP_K_ASK_LIBRARY` live in `rag-config.ts`

### Phase 5: Encoded-URLs audit
**Goal:** Confirm no string-interpolation URL bugs in new RAG endpoints (per ROADMAP-RAG R4 acceptance). Documentation-only.
**Files:**
- REVIEW-R4-hardening.md (audit note)

**Verify:** Manual review of `backend/api/v1/papers.py`, `backend/api/v1/rag.py`.
**Acceptance:**
- [ ] All path parameters are int-typed (FastAPI handles URL-decoding)
- [ ] No manual string concatenation of user-supplied content into URLs
- [ ] Audit pass documented in REVIEW

### Phase 6: Frontend Find-related-papers button
**Goal:** Per-card button surfaces top-3 related papers in a popover. Calls `papersApi.findRelated`.
**Files:**
- `frontend/src/api/client.ts` (extend `papersApi` with `findRelated`)
- `frontend/src/types.ts` (new `RelatedPaperItem` type if not yet present)
- `frontend/src/pages/review/RelatedPapersChip.tsx` (new component)
- `frontend/src/pages/review/CardEditor.tsx` (mount the new component next to ExplainPanel)

**Verify:** `npm --prefix frontend run build` + `npm --prefix frontend run lint` exit 0
**Acceptance:**
- [ ] Button renders next to Explain on every card
- [ ] Click → `useMutation` calls `papersApi.findRelated({query, top_k: 3})`
- [ ] Loading state + results list + ErrorBanner on failure all render correctly

### Phase 7: Frontend tests
**Goal:** Vitest covers RelatedPapersChip behavior.
**Files:**
- `frontend/src/pages/review/__tests__/RelatedPapersChip.test.tsx` (new)

**Verify:** `npm --prefix frontend test:run` exit 0
**Acceptance:**
- [ ] Button renders, click triggers mutation
- [ ] Results render (title, score, link to `/library/:id`)
- [ ] Error → ErrorBanner

## 4. Approach & design patterns

| Pattern | Rationale (one line) | Where it lives |
|---|---|---|
| **Service-layer pure functions** | Service holds business logic; route layer holds HTTP semantics — testable in isolation | `find_related_papers` in `rag_service.py` |
| **Module-level config indirection** (`_use_bit_quantization()`) | Reads `config.settings.USE_BIT_QUANTIZATION` per-call so tests can monkeypatch without restarting | `rag_service.py` |
| **Companion-table for bit quantization** | Float32 source-of-truth stays; bit-table is a derived index built only when the flag is on | `init_db` in `database.py` |
| **Constants extraction module** | One source of truth for tuning knobs; replaces magic numbers scattered across service + route + frontend | `backend/services/rag_constants.py`, `frontend/src/api/rag-config.ts` |
| **TanStack Query `useMutation` for one-shot RAG calls** | Mirrors the existing JSON-RAG client pattern in ExplainPanel's fallback path | `RelatedPapersChip.tsx` |
| **Symmetric fallback ladder** | Stream → JSON → ErrorBanner mirrors ExplainPanel; addresses R3 critique #6 | `AskLibraryPage.tsx` |

Pattern code blocks populated during execution in Section 7.

## 5. Alternatives considered

#### Chunk-aggregation strategy (sum vs. max vs. min-distance)

```python
# Rejected — max-score (take best chunk per paper). Loses information when
# a paper has many moderately-relevant chunks vs. one strong chunk.
SELECT paper_id, MIN(distance) AS score
FROM chunk_embeddings ce JOIN chunks c ON c.id = ce.chunk_id
WHERE ce.embedding MATCH ? AND ce.k = ?
GROUP BY paper_id ORDER BY score
LIMIT 3

# Chosen — sum-of-similarities (inverted distances). Rewards a paper that
# has multiple relevant chunks, which matches the product intent of
# "what else in my library is about this topic?"
# Implemented in Python after the JOIN; SQL stays simple.
agg: dict[int, dict] = {}
for row in rows:
    similarity = 1.0 / (1.0 + row.distance)  # convert distance to similarity
    e = agg.setdefault(row.paper_id, {"score": 0.0, ...})
    e["score"] += similarity
    if row.distance < e["best_chunk_distance"]:
        e["best_chunk_id"] = row.chunk_id
        ...
top = sorted(agg.values(), key=lambda x: -x["score"])[:top_k]
```

Max-score works on toy corpora but degrades when a 200-page review article gets surfaced because its one strongest chunk happened to match — the user wants the paper-level signal, not the per-chunk argmax. Sum-of-similarities (with a per-paper `best_chunk` carve-out for the snippet) gives both: aggregation reflects coverage; the displayed snippet is the strongest passage.

#### Bit-quantization companion-table vs. dimension flag

```python
# Rejected — column-flag on chunk_embeddings (e.g. ALTER TABLE add
# `bit_embedding BLOB`). Requires a v1-incompatible schema change and
# couples the storage strategy to every row.

# Chosen — sibling virtual table `chunk_embeddings_bit` created only
# when USE_BIT_QUANTIZATION=true. Idempotent CREATE; float32 is the
# source of truth and bit is a derived index.
CREATE VIRTUAL TABLE IF NOT EXISTS chunk_embeddings_bit USING vec0(
    chunk_id INTEGER PRIMARY KEY, embedding bit[1536]
)
# Populated by R4+ on demand; init_db only creates the table.
```

The column-flag approach forces a migration even for users who never flip the toggle. A companion table is opt-in storage that costs zero bytes until enabled. The trade-off is that the bit table needs to be populated separately (R4 documents this; the population script is a v1.5 chore alongside the cron-backfill for failed embeddings).

#### Magic constants location

```typescript
// Rejected — hardcode at every call site. Frontend file-search has to
// guess which `3` or `8` is the RAG top_k vs. a CSS magic number.
const TOP_K = 3;  // in ExplainPanel
const TOP_K = 8;  // in AskLibraryPage

// Chosen — single module exported by name.
// frontend/src/api/rag-config.ts
export const TOP_K_EXPLAIN = 3;
export const TOP_K_ASK_LIBRARY = 8;
```

```python
# Rejected — leave constants inline in rag_service.py + rag.py.
# Each is a private module member; touching them risks subtle drift.

# Chosen — backend/services/rag_constants.py centralises the lot.
# rag_service + rag.py re-export their existing names so existing
# tests + imports continue to work.
DEFAULT_TOP_K_SINGLE_PAPER = 3
DEFAULT_TOP_K_CROSS_LIBRARY = 8
PAPER_ID_OVERFETCH_MULTIPLIER = 20
PAPER_ID_OVERFETCH_MAX = 400
MIN_TOP_K = 1
MAX_TOP_K = 20
```

CRITIQUE-r3.md #14 made the architecture-discoverability case explicit. The trade-off is one extra import per call site; in exchange the tuning surface lives in one file with rationale comments.

## 6. Change manifest  [delta against spec]

| File | Change | Why | Lines |
|---|---|---|---|
| `backend/services/rag_constants.py` | new | Single source of truth for top_k + overfetch + rescore knobs | +63 |
| `backend/services/rag_service.py` | mod | `_use_bit_quantization`, `_retrieve_float32`/`_retrieve_bit_quantized` split, `find_related_papers` + helpers | +397 / -56 |
| `backend/db/schemas.py` | mod | `RelatedPapersRequest`, `RelatedPaperItem`, `RelatedPapersResponse` | +47 |
| `backend/api/v1/papers.py` | mod | `POST /papers/related` route (declared BEFORE `/{paper_id}`) | +68 |
| `backend/api/v1/rag.py` | mod | Import `MIN/MAX_TOP_K` from `rag_constants` | +12 / -8 |
| `backend/db/database.py` | mod | Conditional `chunk_embeddings_bit` virtual table + trigger when `USE_BIT_QUANTIZATION=true` | +42 / -1 |
| `tests/services/test_rag_service.py` | mod | 9 new tests: bit-flag path, float32 path, `_use_bit_quantization` indirection, `find_related_papers` × 6, snippet helper × 3 | +376 |
| `tests/api/test_papers.py` | mod | 7 new tests: happy path, default top_k, validation 422, empty corpus, route-not-shadowed | +144 |
| `tests/test_embedding_interface.py` | mod | Pin exact `httpx.Timeout(request, connect)` values | +23 / -2 |
| `tests/test_rag_schema.py` | mod | 3 new tests: bit-table created when flag on, skipped when off, DDL helper shape | +103 |
| `frontend/src/api/rag-config.ts` | new | `TOP_K_EXPLAIN`, `TOP_K_ASK_LIBRARY`, `TOP_K_RELATED_PAPERS` | +18 |
| `frontend/src/api/errors.ts` | new (simplify) | Shared `getErrorMessage` extractor | +28 |
| `frontend/src/api/client.ts` | mod | `papersApi.findRelated` + `RelatedPapersBody` | +11 |
| `frontend/src/types/index.ts` | mod | `RelatedPapersRequest`, `RelatedPaperItem`, `RelatedPapersResponse` | +25 |
| `frontend/src/pages/AskLibraryPage.tsx` | mod | JSON fallback ladder (parity with ExplainPanel) + `TOP_K_ASK_LIBRARY` import | +90 / -34 |
| `frontend/src/pages/review/ExplainPanel.tsx` | mod | Import `TOP_K_EXPLAIN` + shared `getErrorMessage` | +5 / -15 |
| `frontend/src/pages/review/RelatedPapersChip.tsx` | new | Per-card button + popover + `useMutation` | +186 |
| `frontend/src/pages/review/CardEditor.tsx` | mod | Mount `<RelatedPapersChip>` next to `<ExplainPanel>` | +10 |
| `frontend/src/pages/__tests__/AskLibraryPage.test.tsx` | mod | JSON-fallback test | +50 |
| `frontend/src/pages/review/__tests__/RelatedPapersChip.test.tsx` | new | 6 tests | +244 |
| `REVIEW-R4-hardening.md` | new | This document | +(grow) |

Commits in this run:
- `0f97533` — R4 backend (P1 + P2 + P3 + P4-backend)
- `b3e1e95` — R4 frontend (P4-frontend + P6 + P7)
- `4cde501` — simplify: extract `getErrorMessage`

## 7. Per-change breakdown

### `backend/services/rag_constants.py` (new, 63 lines)

**Why:** CRITIQUE-r3.md #14 — magic constants for top_k bounds, paper-id overfetch, and bit-quantization rescore were scattered across `rag_service.py` + `api/v1/rag.py` + the frontend. The R2 cycle-2 review noted these silently degrade at `top_k=20` if any one of them drifts. One module, one rationale block per constant, one update site.

**Key construct:** module-level constants with prose comments.

```python
DEFAULT_TOP_K_SINGLE_PAPER = 3
DEFAULT_TOP_K_CROSS_LIBRARY = 8
MIN_TOP_K = 1
MAX_TOP_K = 20
PAPER_ID_OVERFETCH_MULTIPLIER = 20
PAPER_ID_OVERFETCH_MAX = 400
RELATED_PAPERS_OVERFETCH_MULTIPLIER = 30
BIT_QUANTIZATION_RESCORE_FACTOR = 3
```

**Walkthrough:** Each constant carries the calibration rationale next to it — without that, the file is just a wall of magic numbers in a different file. `PAPER_ID_OVERFETCH_MAX=400` is the calibrated upper bound: `MAX_TOP_K * PAPER_ID_OVERFETCH_MULTIPLIER`, so at the route ceiling the over-fetch multiplier doesn't silently degrade (R2 cycle-2 #5). `BIT_QUANTIZATION_RESCORE_FACTOR=3` matches the Qdrant published recipe — change it and the 98.47% recall@10 claim no longer transfers. `RELATED_PAPERS_OVERFETCH_MULTIPLIER=30` is higher than the single-paper overfetch because the related-papers aggregation needs more chunks per paper to produce a stable signal.

### `backend/services/rag_service.py` (heavy mod, +397 / -56)

**Why:** Three orthogonal changes converge on this file: P1 adds `find_related_papers`, P3 adds the bit-quantization branch in `retrieve`, P4-backend re-exports the centralized constants. Done in one commit because the constants change touches every function that owns one.

**Key construct 1 — `_use_bit_quantization` indirection:**

```python
def _use_bit_quantization() -> bool:
    """Read the `USE_BIT_QUANTIZATION` flag at call-time, not import-time.

    Indirection exists so tests can monkeypatch ``config.settings.USE_BIT_QUANTIZATION``
    after this module has already been imported.
    """
    return bool(getattr(_settings, "USE_BIT_QUANTIZATION", False))
```

The capture-at-import alternative (`USE_BIT_QUANTIZATION = bool(...)` at module top) would force `importlib.reload` between tests. One attribute lookup per `retrieve()` call is cheap; the test ergonomics are worth far more.

**Key construct 2 — two-stage bit retrieval:**

```python
def _retrieve_bit_quantized(db, *, query_bytes, top_k, knn_k, user_id, paper_id):
    coarse_k = max(top_k * BIT_QUANTIZATION_RESCORE_FACTOR, knn_k)
    coarse_k = min(coarse_k, PAPER_ID_OVERFETCH_MAX)
    return db.execute(sql_text("""
        WITH coarse AS (
            SELECT chunk_id
            FROM chunk_embeddings_bit
            WHERE embedding MATCH vec_quantize_binary(:qvec) AND k = :coarse_k
        )
        SELECT ce.chunk_id, ce.distance, c.paper_id, ...
        FROM chunk_embeddings ce
        JOIN coarse ON coarse.chunk_id = ce.chunk_id
        JOIN chunks c ON c.id = ce.chunk_id
        WHERE ce.embedding MATCH :qvec AND ce.k = :coarse_k
          AND c.user_id = :user_id
          AND c.embedding_status = 'ready'
          AND (:paper_id IS NULL OR c.paper_id = :paper_id)
        ORDER BY ce.distance
        LIMIT :top_k
    """), {...}).all()
```

`vec_quantize_binary(:qvec)` is load-bearing: without it the bit-MATCH raises *"Query vector for the 'embedding' column is expected to be of type bit, but a float32 vector was provided."* That error was caught during test execution and the SQL was updated to wrap the binding. The CTE keeps the round-trip count at one — the float32 rescore happens in the same statement that does the coarse filter.

**Key construct 3 — `find_related_papers` aggregation:**

```python
agg: dict[int, dict] = {}
for row in rows:
    similarity = 1.0 / (1.0 + float(row.distance))
    entry = agg.get(row.paper_id)
    if entry is None:
        entry = {
            "paper_id": row.paper_id, "title": row.title, ...,
            "score": 0.0,
            "best_chunk_id": row.chunk_id,
            "best_chunk_distance": float(row.distance),
            "page_start": row.page_start,
            "snippet": _truncate_snippet(row.text),
        }
        agg[row.paper_id] = entry
    entry["score"] += similarity
    if float(row.distance) < entry["best_chunk_distance"]:
        entry["best_chunk_id"] = row.chunk_id
        entry["best_chunk_distance"] = float(row.distance)
        ...

ranked = sorted(agg.values(), key=lambda e: -e["score"])[:top_k]
```

Aggregation runs in Python after the JOIN rather than as a SQL `GROUP BY` because the per-paper `best_chunk_*` carve-out needs `argmin` over multiple columns, which is awkward in SQLite without window functions. The Python loop is O(rows) where rows is bounded at 600 (top_k=20 × overfetch=30); flat-iteration in Python is ~microseconds at that scale. The internal `best_chunk_distance` is dropped from the response — it's only used for the snippet selection.

### `backend/db/database.py` (mod, +42 / -1)

**Why:** R0 surfaced the `USE_BIT_QUANTIZATION` flag; R4 plumbs it through `init_db` so flipping the flag results in the companion table existing. The cascade trigger mirrors the float32 one so cleanup is symmetric.

**Key construct:** conditional DDL emission inside `init_db`.

```python
conn.execute(text(_chunk_embeddings_ddl(expected_dim)))
conn.execute(text(_CHUNK_EMBEDDINGS_DELETE_TRIGGER))
if USE_BIT_QUANTIZATION:
    conn.execute(text(_chunk_embeddings_bit_ddl(expected_dim)))
    conn.execute(text(_CHUNK_EMBEDDINGS_BIT_DELETE_TRIGGER))
conn.commit()
```

**Walkthrough:** Default-off behaviour is unchanged. When the flag is on, the companion table + trigger land idempotently (CREATE IF NOT EXISTS). The trigger is critical: FK CASCADE doesn't reach virtual tables, so without the bit-trigger every paper-delete would leak `chunk_embeddings_bit` rows that would still match KNN queries (ghost chunk_ids — same recall-and-correctness bug R0's #C2 fixed for the float table). Tests in `test_rag_schema.py::test_init_db_creates_bit_table_when_flag_on` + `_skips_bit_table_when_flag_off` pin both branches.

### `backend/api/v1/papers.py` (mod, +68)

**Why:** P1 ships the `/related` endpoint. Route ordering is critical — `/related` must be registered BEFORE `/{paper_id}` so FastAPI's path matcher doesn't capture "related" as a `paper_id` int.

**Key construct:**

```python
# ---------- POST /related ----------
# Declared BEFORE `/{paper_id}` so FastAPI's path matcher resolves
# `/related` here rather than treating "related" as a `paper_id` int.

@router.post("/related", response_model=RelatedPapersResponse)
def find_related_papers_endpoint(
    body: RelatedPapersRequest,
    db: Session = Depends(get_db),
):
    query_text = (body.query or "").strip()
    if not query_text:
        raise HTTPException(status_code=422, detail="`query` must be a non-empty string")
    if body.top_k is not None and not (MIN_TOP_K <= body.top_k <= MAX_TOP_K):
        raise HTTPException(status_code=422, detail=f"`top_k` must be between {MIN_TOP_K} and {MAX_TOP_K}")
    resolved_top_k = body.top_k if body.top_k is not None else DEFAULT_TOP_K_SINGLE_PAPER
    items = rag_service.find_related_papers(db=db, query=query_text, top_k=resolved_top_k)
    return RelatedPapersResponse(items=[RelatedPaperItem(**item) for item in items])
```

**Walkthrough:** Mirrors `/rag/query`'s validation envelope — empty query → 422, out-of-range top_k → 422. The `test_related_does_not_shadow_paper_detail_route` test was the canary that proved ordering matters: it posts to `/related` after `_patch_related_embed`, sees the empty corpus produce `{items: []}` at 200, and that's the proof the route dispatcher reached the new endpoint instead of trying to int-parse "related". I tried a `GET /related` shadow test first (would 405 if registered, 422 if shadowed) — that failed because `GET /{paper_id}` legitimately returns 422 for non-int subpaths, so the cross-method test couldn't disambiguate. The POST-only test is the correct shape.

### `frontend/src/pages/review/RelatedPapersChip.tsx` (new, 186 lines)

**Why:** P6 — the headline UX deliverable. Per-card button + popover.

**Key construct — `useMutation` wiring:**

```tsx
const mutation = useMutation<RelatedPapersResponse, Error, RelatedPapersBody>({
  mutationFn: async (body) => {
    const resp = await papersApi.findRelated(body);
    return resp.data as RelatedPapersResponse;
  },
});

const handleToggle = useCallback(() => {
  const next = !open;
  setOpen(next);
  if (next && mutation.isIdle) {
    mutation.mutate({ query: queryText, top_k: TOP_K_RELATED_PAPERS });
  }
}, [open, mutation, queryText]);
```

**Walkthrough:** `useMutation` (not `useQuery`) because the call is user-initiated and imperative — the button is the trigger, not the card mount. Mutation semantics also disable auto-retry/refetch behaviours that don't apply to an RPC. `mutation.isIdle` gates the first-expand fire so collapse-then-reopen doesn't re-hit the API; the explicit `Try again` button is the manual retry. The result render branches on the four useMutation states (`isPending` / `isError` / `isSuccess+empty` / `isSuccess+items`) — each one a separate branch in the JSX, no nested ternaries.

### `frontend/src/pages/AskLibraryPage.tsx` (mod, +90 / -34)

**Why:** P4 from CRITIQUE-r3.md #6 — surface asymmetry between ExplainPanel and AskLibraryPage.

**Key construct — JSON-fallback ladder:**

```tsx
try {
  await streamRagQuery({ query, paper_id: null, top_k: TOP_K_ASK_LIBRARY }, {...}, ac.signal);
} catch (err) {
  if (!isActive()) return;
  if (ac.signal.aborted) { setIsPending(false); return; }
  const isFatal = err instanceof FatalStreamError;
  try {
    await runFallbackJsonQuery(query, isActive);
  } catch (jsonErr) {
    if (isFatal) console.warn('Ask Library: stream open failed; JSON fallback also failed', err);
    if (isActive()) setStreamError(getErrorMessage(jsonErr, 'Failed to get an answer. Please try again.'));
  } finally {
    if (isActive()) { setIsPending(false); abortRef.current = null; }
  }
}
```

**Walkthrough:** Mirrors ExplainPanel almost line-for-line. The `isActive()` closure guard threads through both the JSON fallback's state mutations and the catch-of-catch, so a Regenerate or unmount mid-fallback doesn't strobe the UI. The R3 cycle-1 reviewer flagged the asymmetry as "Ask Library is stuck on hostile networks where ExplainPanel recovers transparently" — R4 closes that.

## 8. Simplification pass

### Simplification 1 — `frontend/src/api/errors.ts` (new) — extract shared `getErrorMessage`

**Commit:** `4cde501`
**Reasoning:** ExplainPanel + AskLibraryPage + RelatedPapersChip each carried a private `getErrorMessage` helper with the same three-tier ladder (response.data.detail → Error.message → fallback). The first two predate R4; RelatedPapersChip would have been the third copy. Simplify-pass agent (modeled inline here since the `Agent` tool isn't available in this run) flagged it as a DRY violation.
**Justification:** DRY. Three implementations of the same axios-error → user-string transformation will drift the moment one page handles a new error shape and the others don't. One module, one update site.

```diff
+ // frontend/src/api/errors.ts (new)
+ export function getErrorMessage(
+   err: unknown,
+   fallback = 'Something went wrong. Please try again.',
+ ): string {
+   const maybeAxios = err as
+     | { response?: { data?: { detail?: string } } }
+     | undefined;
+   const detail = maybeAxios?.response?.data?.detail;
+   if (typeof detail === 'string' && detail.length > 0) {
+     return detail;
+   }
+   if (err instanceof Error && err.message) {
+     return err.message;
+   }
+   return fallback;
+ }
```

And the diff at each call site:

```diff
- function getErrorMessage(err: unknown): string {
-   const maybeAxios = err as
-     | { response?: { data?: { detail?: string } } }
-     | undefined;
-   const detail = maybeAxios?.response?.data?.detail;
-   if (typeof detail === 'string' && detail.length > 0) {
-     return detail;
-   }
-   if (err instanceof Error && err.message) {
-     return err.message;
-   }
-   return 'Failed to generate explanation. Please try again.';
- }
+ // `getErrorMessage` lives in `frontend/src/api/errors.ts` —
+ // one extractor, three callers. Each page passes its own
+ // fallback string for the no-detail no-message case.
```

The per-page fallback strings are preserved by passing them as the second argument: ExplainPanel uses `'Failed to generate explanation. Please try again.'`, AskLibrary uses `'Failed to get an answer. Please try again.'`, RelatedPapersChip uses `'Failed to find related papers. Please try again.'`.

## 9. Verification log

| Phase | Test command | Result | Output snippet |
|---|---|---|---|
| 1 (backend) | `.venv/bin/python -m pytest tests/services/test_rag_service.py tests/api/test_papers.py -q` | pass | `31 + 28 passed` |
| 2 | `.venv/bin/python -m pytest tests/test_embedding_interface.py -q` | pass | `8 passed in 0.16s` |
| 3 | `.venv/bin/python -m pytest tests/test_rag_schema.py -q` | pass | `27 passed in 0.27s` |
| 4+6+7 (frontend) | `npm --prefix frontend run test:run` | pass | `Test Files 13 passed (13) · Tests 81 passed (81)` |
| 5 (audit) | Manual grep for URL interpolation in `backend/api/v1/papers.py` + `rag.py` | pass | No string-interpolation of user content found |
| simplify | `npm --prefix frontend run test:run` after extracting `errors.ts` | pass | `81 passed` |
| **Full backend** | `.venv/bin/python -m pytest -q --cov=modules --cov=backend` | **pass** | **`303 passed in 9.64s` · `TOTAL 2079 350 83.2%`** |
| **Full frontend** | `npm --prefix frontend run test:run` | **pass** | **`Test Files 13 passed · Tests 81 passed`** |
| **Frontend lint** | `npm --prefix frontend run lint` | **pass** | exit 0, no output |
| **Frontend build** | `npm --prefix frontend run build` | **pass** | `✓ built in 405ms · 356.20 kB · 112.39 kB gzip` |

**Encoded-URLs audit (P5):** Reviewed `backend/api/v1/papers.py` and `backend/api/v1/rag.py`. All path parameters are int-typed (`paper_id: int`), FastAPI handles URL-decoding automatically. The new `/related` route uses a JSON body — no query-string interpolation. No `f"..."` URL construction with user content. Audit passes.

## 10. Best-practice notes & external docs

- **sqlite-vec bit-quantization** ([asg017/sqlite-vec](https://github.com/asg017/sqlite-vec)) — `bit[N]` column type stores 1 bit per dimension; `vec_quantize_binary(:qvec)` converts a float32 query vector to the bit form vec0's MATCH expects. Used in `_retrieve_bit_quantized`:
  ```sql
  WHERE embedding MATCH vec_quantize_binary(:qvec) AND k = :coarse_k
  ```

- **FastAPI route ordering** ([fastapi.tiangolo.com — Path Parameters and Numeric Validations](https://fastapi.tiangolo.com/tutorial/path-params/)) — static paths must be declared BEFORE typed path-parameter patterns or the matcher captures them. Our `/related` route is registered above `/{paper_id}` for this reason.
  ```python
  @router.post("/related", response_model=RelatedPapersResponse)  # MUST be first
  def find_related_papers_endpoint(...): ...

  @router.get("/{paper_id}", response_model=PaperWithChunksResponse)
  def get_paper_endpoint(paper_id: int, ...): ...
  ```

- **TanStack Query `useMutation`** ([tanstack.com/query/v5/docs/react/guides/mutations](https://tanstack.com/query/v5/docs/react/guides/mutations)) — RPC-shaped calls (POST that triggers a side effect or one-shot fetch) belong here, not in `useQuery`. The four-state model (`isIdle`/`isPending`/`isError`/`isSuccess`) maps cleanly to the popover's render branches:
  ```tsx
  const mutation = useMutation<RelatedPapersResponse, Error, RelatedPapersBody>({
    mutationFn: async (body) => (await papersApi.findRelated(body)).data,
  });
  ```

- **httpx.Timeout four-pool model** ([python-httpx.org — Timeout Configuration](https://www.python-httpx.org/advanced/timeouts/)) — `httpx.Timeout(read, connect=C)` sets `read=read=...` and `connect=C` explicitly. The embedding-interface test asserts both `timeout.read == EMBEDDING_REQUEST_TIMEOUT_SECONDS` and `timeout.connect == EMBEDDING_CONNECT_TIMEOUT_SECONDS`.

## 11. Reviewer findings  [inline reviewer notes]

The `Agent` subagent tool isn't available in this run, so this section is an inline reviewer pass against the diff rather than a fresh-context Opus review. Findings are flagged at the same severity I'd expect from a `/critique` pass but no formal third-party review was conducted.

### Bit table population is a documented gap, not just a feature flag

**Category:** Architecture
**Source:** New discovery

**What your code does:**

`init_db` creates `chunk_embeddings_bit` when `USE_BIT_QUANTIZATION=true`. `_retrieve_bit_quantized` queries it via `vec_quantize_binary(:qvec)`. But there is **no path that populates the bit table** — `paper_service.py`'s ingestion writes only to `chunk_embeddings` (the float32 table).

**What production does instead:**

Either:
1. A `paper_service.create_paper_from_pdf` extension that, when the flag is on, also writes a `vec_quantize_binary(...)` row into `chunk_embeddings_bit`.
2. A standalone `scripts/backfill_bit_quantization.py` that walks `chunk_embeddings` and writes bit-quantized siblings.

**Why it matters:**

A user who flips the flag with a non-empty corpus will see `_retrieve_bit_quantized` execute against an empty `chunk_embeddings_bit` table, return zero results, and the float32 fallback never fires (the bit-path SQL is unconditional once the flag is on). The `find_related_papers` button would silently break.

**The improvement:**

Either add the bulk-quantize step to ingestion, or — given the v1 scope — add a code-comment + a documented backfill script. The roadmap noted this as a v1.5 operational chore; the rationale should land in `RAG-DECISIONS.md` so the gap is explicit.

**Resources:**
- sqlite-vec docs on `vec_quantize_binary` — applies to per-row INSERTs as well as MATCH queries.

### `find_related_papers` could leak `embedding_status='ready'` chunks from other users in mixed-tenant setups

**Category:** Robustness
**Source:** New discovery

**What your code does:**

The SQL has `WHERE c.user_id = :user_id` already. ✓

**Why it matters:**

This isn't actually a bug — flagged here to confirm the user_id filter is in place. The test `test_user_id_filter` covers it. False alarm; including for completeness.

### `useMutation` does not auto-cancel on unmount

**Category:** Robustness
**Source:** New discovery

**What your code does:**

`RelatedPapersChip` doesn't pass an `AbortSignal` to the mutation. When the card unmounts mid-fetch, the network request continues; the mutation's state setter runs against an unmounted component (React 18 silently absorbs it).

**What production does instead:**

```tsx
const mutation = useMutation<RelatedPapersResponse, Error, RelatedPapersBody>({
  mutationFn: async (body) => {
    const controller = new AbortController();
    // Hook into the mutation's onMutate to register the controller,
    // or use the second `mutationFn` arg's `signal` once TanStack v5
    // exposes it.
    const resp = await papersApi.findRelated(body, { signal: controller.signal });
    return resp.data;
  },
});
```

**Why it matters:**

In practice the latency for `/papers/related` is sub-second on a v1-scale corpus, so the window for unmount-during-fetch is small. But on slow networks or larger corpora, this is a real leak. Mirrors the AbortController pattern already in ExplainPanel and AskLibraryPage. Defer to R4+1.

**The improvement:**

Wire AbortController through `papersApi.findRelated` and pass `signal` from a ref the component clears on unmount. Same shape as the cancellation guards in the streaming pages.

### Score is the raw aggregated similarity — not normalized

**Category:** Ergonomics
**Source:** Knowledge Map (naive-first)

**What your code does:**

The `score` field is `sum(1/(1+distance))` across all retrieved chunks for that paper. Its magnitude depends on how many chunks matched — a 200-page paper with many moderately-relevant chunks scores higher than a focused 10-page paper with one strong chunk.

**Why it matters:**

The UI shows `score 1.23` next to each paper. The user has no calibration for what "1.23" means; the only useful info is the ordering. A future v1.5 polish would either:
1. Normalize to [0, 1] per-query (divide by the top result's score), or
2. Show "rank 1 of 3" instead of a numeric score, or
3. Show a per-chunk-count-bucketed score so users compare apples to apples.

**The improvement:**

For v1, the rank ordering is enough; the score is supplementary UX. Flag for v1.5 alongside the "what does this distance mean" question that always crops up with raw KNN scores.

### Test for bit-quantization flag changes module state but doesn't `tmp_path`-isolate fully

**Category:** Test quality
**Source:** New discovery

**What your code does:**

`test_init_db_creates_bit_table_when_flag_on` and `..._skips_bit_table_when_flag_off` use `importlib.reload(_settings_mod)` / `..._db_mod` to pick up the new env var. They restore at the end (another `reload`), but if the test crashes between the reload-on and the reload-back, the next test in the file sees a stale module.

**Why it matters:**

In CI on the happy path it's fine. A genuine ordering-dependent failure would be hard to debug.

**The improvement:**

Use pytest's `monkeypatch.context()` or a fixture with a teardown that restores `config.settings` regardless of test outcome. For v1, the existing teardown is acceptable.

## 12. Production deltas & future plans

| Area | What we did | What production does | Why we deviated | Trigger to upgrade |
|---|---|---|---|---|
| **Bit-quantization population** | Companion table + retrieval query path; population is a documented gap | Ingestion-time dual-write or a backfill cron | v1 corpus stays small; the flag is an escape hatch, not a default | First user crosses 50K chunks AND p95 query latency > 30ms |
| **Find-related score normalization** | Raw `sum(1/(1+distance))`, unnormalized | Per-query normalization to [0, 1] or rank-based display | Numeric score is supplementary UX in v1 — rank ordering is enough | First user reports "what does score 1.23 mean?" |
| **`useMutation` cancellation** | No AbortSignal threaded through `papersApi.findRelated` | AbortController on every imperative mutation, cleared on unmount | Sub-second latency for `/papers/related` at v1 corpus scale | Slow-network user reports duplicate-fetch toasts, or corpus grows past 5x |
| **Constants location** | `backend/services/rag_constants.py` + `frontend/src/api/rag-config.ts` | Single config envelope synced via OpenAPI codegen | Two-source-of-truth synced by file naming and comments | Backend defaults drift from frontend overrides without test coverage |
| **JSON fallback ladder duplication** | ExplainPanel + AskLibraryPage carry near-identical try/catch/finally trees | Extract a shared `useRagStreamWithFallback` hook | The duplication is mechanical but the state-machine shape is the same | Third caller needs the same ladder (R4+1+) |
| **Snippet truncation** | 300-char string truncation in Python | Server-side LLM-summarized snippet, or client-side word-boundary truncation | The user reads the snippet to triage "is this the right paper" — full-sentence truncation is fine for now | First user complaint about cut-mid-word snippets |

### Production sketches

**Bit-quantization dual-write at ingestion** — what the upgrade looks like:

```python
# backend/services/paper_service.py (production sketch)
def _write_chunk_embedding(db, chunk_id: int, vec_bytes: bytes):
    db.execute(
        text("INSERT INTO chunk_embeddings(chunk_id, embedding) VALUES (:cid, :e)"),
        {"cid": chunk_id, "e": vec_bytes},
    )
    if USE_BIT_QUANTIZATION:
        # Mirror to the bit-quantized companion table so KNN
        # against it returns the same chunk IDs.
        db.execute(
            text(
                "INSERT INTO chunk_embeddings_bit(chunk_id, embedding) "
                "VALUES (:cid, vec_quantize_binary(:e))"
            ),
            {"cid": chunk_id, "e": vec_bytes},
        )
```

**Shared streaming hook** — what de-duplication of the JSON-fallback ladder would look like:

```ts
// frontend/src/hooks/useRagStreamWithFallback.ts (production sketch)
export function useRagStreamWithFallback(
  body: RAGQueryRequest,
  fallback: () => Promise<RAGAnswer>,
) {
  const [state, setState] = useState<RagStreamState>('idle');
  const abortRef = useRef<AbortController | null>(null);
  // ... three-phase ladder: streamRagQuery → fallback() → error
  // ... isActive() guard, cancelInFlight, unmount cleanup
  return { state, ..., run, cancel };
}
```

ExplainPanel and AskLibraryPage would shrink to a few dozen lines each.

### Bit-quantization backfill plan (CRITIQUE-r4 #1 — added during review-loop Cycle 1)

The R4 implementation surfaced a populate gap: `_retrieve_bit_quantized`
reads from `chunk_embeddings_bit`, but `paper_service` ingestion only
inserts into `chunk_embeddings`. Flipping `USE_BIT_QUANTIZATION=true` on
a corpus ingested with the flag off would silently return zero results
for every query — the coarse bit-MATCH would find no rows.

The R4 review-loop Cycle 1 fix landed TWO guards (a startup warning + a
runtime fallback in `retrieve()`) so the gap can't silently degrade the
user experience. The full backfill remains a v1.5 operational chore:

**v1.5 deliverables:**

1. `scripts/backfill_bit_quantization.py` — script that:
   - Reads every `chunk_id` in `chunk_embeddings` whose corresponding
     row is missing from `chunk_embeddings_bit`.
   - For each missing chunk, runs `INSERT INTO chunk_embeddings_bit(chunk_id, embedding) SELECT chunk_id, vec_quantize_binary(embedding) FROM chunk_embeddings WHERE chunk_id = :cid`.
   - Logs progress (chunks/sec, ETA) and emits a final reconciliation
     report (`{float_count, bit_count, delta_after_run}`).
   - Idempotent: safe to run on a partially-backfilled corpus.

2. Wire backfill into `paper_service.create_paper_from_pdf` /
   `embed_chunks_for_paper` when the flag is on, so newly-ingested
   chunks land in both tables atomically. This closes the gap for
   future ingests without needing the backfill script.

3. CI/integration test: with the flag on, an ingest must land rows in
   both tables; a retrieve must succeed via the bit path (not the
   fallback warning).

**R4 review-loop Cycle 1 guards (NOT a substitute for the backfill,
just a safety net):**

- `init_db()` emits a `WARNING` at startup when the flag is on and the
  bit table is under-populated relative to the float table. Operators
  see this in their logs before the first query returns empty.
- `retrieve()` detects an empty bit-path result and falls back to the
  float32 path, logging a per-query `WARNING` so the issue is visible
  even if the startup warning was missed. The user sees the correct
  results; the operator sees the signal.

Once the backfill is run and the two tables are in sync, both guards
become silent no-ops (zero perf cost).

## 13. Consequences & known follow-ups

**Acceptance-criteria status (from Section 3):**

- [x] **P1.** `find_related_papers` returns top-3 papers ordered by aggregated score, deduped by `paper_id`. Empty corpus → 200 with empty items. Validation 422 on empty query or out-of-range `top_k`. (covered by 6 service tests + 7 API tests)
- [x] **P2.** `test_init_constructs_openai_client` now pins the exact `httpx.Timeout(read, connect)` values from `EMBEDDING_REQUEST_TIMEOUT_SECONDS` / `EMBEDDING_CONNECT_TIMEOUT_SECONDS`.
- [x] **P3.** `init_db` creates `chunk_embeddings_bit` iff `USE_BIT_QUANTIZATION=true`. `_use_bit_quantization()` indirection lets tests monkeypatch settings at call time. Bit-path SQL uses `vec_quantize_binary(:qvec)`. Float32 default path unchanged. (3 schema tests + 3 service tests)
- [x] **P4.** AskLibraryPage falls back to JSON when stream rejects (test covers stream-reject → JSON-success). Frontend `TOP_K_*` constants in `rag-config.ts`; backend constants in `rag_constants.py`. Existing `_MIN/MAX_TOP_K` re-imported.
- [x] **P5.** Encoded-URLs audit: no string interpolation of user content into URLs across `papers.py` + `rag.py`. All path params are int-typed. Documented in §9.
- [x] **P6.** `RelatedPapersChip` mounts in `CardEditor` next to `<ExplainPanel>`. `useMutation` against `papersApi.findRelated`. Loading/empty/error/success branches all rendered.
- [x] **P7.** 6 tests in `RelatedPapersChip.test.tsx`.

**Outstanding for follow-up (not blocking this milestone):**

- Bit-quantization populate path (Reviewer Finding 1 in §11). Add a code-comment in `paper_service.py` referencing the gap; full backfill is a v1.5 chore.
- `RelatedPapersChip` AbortSignal threading (Reviewer Finding 3 in §11).
- Score normalization for the related-papers UI (Reviewer Finding 4).
- Consider extracting `useRagStreamWithFallback` if a third caller materialises.

**Things this run deliberately did NOT do:**

- No `learning-docs/` closeout entry (main-context handles).
- No Notion journal entry (main-context handles).
- No update to `ROADMAP-RAG.md` Status table (main-context handles after the review-loop agent runs).
- No `/critique` or `/critique-fix` (separate review-loop agent).
- The `Agent` subagent tool wasn't available, so §11's reviewer findings are an inline pass by the implementer, not a fresh-context Opus review. The review-loop agent (separate run) is the canonical reviewer.

## 14. Appendix

**Commits in this run:**
- [`0f97533`](https://github.com/kubera-a/flashcardGenerator/commit/0f97533) — R4 backend: find-related-papers endpoint + bit-quantization + constants extraction
- [`b3e1e95`](https://github.com/kubera-a/flashcardGenerator/commit/b3e1e95) — R4 frontend: Find-related-papers button + AskLibrary JSON fallback + constants extraction
- [`4cde501`](https://github.com/kubera-a/flashcardGenerator/commit/4cde501) — simplify(frontend/src/api/errors.ts): extract shared getErrorMessage

**Roadmap state at completion:** [ROADMAP-RAG.md@`4cde501`](https://github.com/kubera-a/flashcardGenerator/blob/4cde501/ROADMAP-RAG.md) — R0/R1/R2/R3 complete, R4 implementation complete (pending review-loop closeout).

---

### How to read this document
Section 3 is what we promised. Section 6 is what we delivered. Section 8 is what the simplify pass cleaned up afterwards. Section 11 is what an inline reviewer pass surfaced (no fresh-context subagent available in this run — the review-loop agent will run that pass separately). Section 12 is the road ahead. Section 13 is what's still outstanding.
