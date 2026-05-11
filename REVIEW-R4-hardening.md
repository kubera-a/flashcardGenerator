# Review: R4 — Hardening + Find-related-papers button

## Status
**Phase:** in-progress (spec frozen)
**Started:** 2026-05-12 at `d2b3ba3` (merge-base against `feature/rag-r3-streaming`)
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
