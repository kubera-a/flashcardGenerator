# Brainstorm V2 — Synthesis after 4 parallel critiques

**Status:** Draft 2, written 2026-05-11. Replaces `BRAINSTORM.md` as the working brief. Synthesis of `CRITIQUE-brainstorm-{product-ux,technical,build-cost,integration}.md`.

The four parallel critic agents (opus 4.7) converged on enough findings that V2 is materially smaller than V1. The cuts are intentional and load-bearing.

---

## Convergent verdict (all 4 critics)

Three findings appeared in three or four critiques independently:

1. **Zotero is premature for v1.** Every critic except product-ux flagged it as the worst time-sink (auth flows, attachment storage variants, no webhooks, per-library API key scoping). Build-cost called it the "looks 1-day, actually 1-week trap." Defer to v1.5 with `.bib` upload as the fallback path.
2. **Concept extraction + chips (Flow 3) is unresolved.** Three critics independently said the 4 options listed in V1's Axis 5 are mutually incommensurable, and that picking one needs its own `/survey`. The user's "click concepts → papers" intent is satisfiable by a per-card "Find related papers" button (single retrieval) without a concept-extraction subsystem. Defer.
3. **Flows 1 and 2 collapse to one endpoint.** Build-cost was explicit: "both are retrieve N chunks → stream answer with citations differing only by `WHERE paper_id = ?`." Frontend stays as two pages with different scopes; backend is one route.

These three cuts alone trim V1 from ~10-12 milestones (build-cost's count of the original) to 4.

---

## What V1 actually ships

### Trimmed user flows

| Flow | Status | Notes |
|---|---|---|
| **F1 — Explain this card** | **V1 headline** | Per-card "Explain" affordance. Retrieves from the card's source paper. Citation-first answer. |
| **F2 — Ask Library** | V1 | Standalone page. Same `/rag/query` endpoint, no `paper_id` filter. Citations grouped per paper. |
| **F3 — Concept chips on cards** | **Defer to v1.5** | Replaced in V1 by a "Find related papers" button (single retrieval, no extraction). |
| **F4 — Zotero import** | **Defer to v1.5** | V1 ships `.bib` upload fallback only. |

### Latency budget for F1 (Explain)

Set deliberately. Product-ux and technical both flagged the absence of a budget in V1.

- **Time-to-first-token (TTFT):** ≤ 2.0s p50, ≤ 2.5s p95.
- **Full response:** ≤ 5s for a 200-word explanation at typical chat throughput.
- **Retrieval k:** 3 chunks for F1 (single-paper, tight scope), 8 for F2 (cross-paper).
- **Streaming required** to keep TTFT believable — non-streaming v1.0, streaming added in R4. The UI gets a loading skeleton during the retrieve+prompt-build phase (~50-200ms) and starts streaming as soon as tokens flow.

### Component changes from V1

| V1 component | V2 fate |
|---|---|
| Knowledge Service | Kept, slimmed — no concept-extraction sub-component in V1 |
| Concept Service | **Deferred entirely to v1.5** |
| Zotero Adapter | **Deferred entirely to v1.5** (skeleton `.bib` parser only) |
| Storage layer | Kept, with explicit `user_id INTEGER NOT NULL DEFAULT 1` on every new table (per technical critic's position-taken on V1 Open Q #6) |

### Reuse map (from integration critic)

| What V1 called "new" | What it actually is |
|---|---|
| Knowledge Service chunking | **Reuse** `pdf_processor.segment_content` + `markdown_processor` (already chunks) |
| Knowledge Service RAG generation | **Extend** `LLMInterface` with a streaming variant (`stream_generate_completion`) — this is the pre-work milestone |
| Knowledge Service embeddings config | **New** `EMBEDDING_CONFIG` in `config/settings.py` — parallel to `LLM_CONFIG`, not an extension of it (per integration critic's M3-invariant call-out) |
| Per-call retry | **Reuse** `_RETRY_LLM` for the non-streaming generation path; streaming path uses fresh logic (tenacity can't retry mid-stream) |
| Frontend router | **Reuse** existing route-element pattern; do NOT migrate to `createBrowserRouter` in V1 — that's its own milestone |
| Frontend test wrappers | **Reuse** M6's `renderWithProviders`/`renderWithProvidersAndUser` |
| Backend test fixtures | **Extend** M5's `conftest.py` with `mock_embedding_response`, `tmp_chunks`, `mock_retrieval_result`, `sqlite_vec_engine` |

---

## V1 milestones (4 + pre-work)

Naming continues the M1-M7 sequence so the ROADMAP is contiguous:

### R0 — Pre-work: streaming variant + schema substrate

**Goal:** lay foundations that don't make sense to bundle into a feature milestone.

**Deliverables:**
- `LLMInterface.stream_generate_completion(prompt, system_prompt, **kwargs) -> AsyncIterator[str]` for both Anthropic and OpenAI SDKs (use their native streaming APIs, not chunking the final response).
- A documented position on retry semantics for streams: pre-stream errors are retried via `_RETRY_LLM`; mid-stream errors are NOT retried (we surface the failure to the user with a "regenerate" affordance). Land this as a docstring on the new method.
- `EMBEDDING_CONFIG` in `config/settings.py` parallel to `LLM_CONFIG`. Default `openai.text-embedding-3-small`, full 1536 dims (do NOT truncate to 512 — technical critic was emphatic that the prior SURVEY's 512-truncation was for the card-dedupe use case, not RAG-query).
- `sqlite-vec` SQLite extension wired into the existing `backend/db/database.py` engine creation. Test fixture in `tests/conftest.py` loading the extension at session scope. Conditional on platform (extension binary differs Linux/macOS/Win).
- Schema migration: `Paper`, `Chunk`, `Embedding` tables — with `user_id INTEGER NOT NULL DEFAULT 1` on every one. Forward-compatible with v2 multi-user. No `Concept*` tables yet.
- `Paper.source_session_id` is a nullable FK to `Session` (lets a card-gen session record which paper it came from, without creating a hard dependency). Sessions remain short-lived; papers are long-lived.

**Acceptance:**
- `_RETRY_LLM` tests still pass; new streaming method has unit tests for happy-path and mid-stream-error-surfaces-to-user paths.
- `sqlite-vec` loads on the test runner; one trivial flat-KNN test passes.
- Schema migration applies cleanly to a fresh DB and to a DB with existing sessions/cards (idempotent).

### R1 — Ingestion + Library page

**Goal:** users can upload a PDF or `.bib`, see all their papers, search/filter, and re-read passages.

**Deliverables:**
- Unified ingestion API: `POST /api/v1/papers` accepts either a PDF file or a `.bib` file or a JSON body with metadata-only. PDF path reuses `pdf_service` to extract text + chunks. Markdown ZIP path reuses `markdown_processor`. `.bib` parses references and creates metadata-only papers (no chunks until a PDF is later uploaded).
- Each ingested chunk gets an embedding via `EMBEDDING_CONFIG`.
- `GET /api/v1/papers` — list with pagination, filter by source (uploaded vs `.bib`), search by title/author/abstract.
- `GET /api/v1/papers/{id}` — paper detail with chunks list + per-chunk page references.
- Frontend Library page (`/library`) at one route. Reuses the M7 `ErrorBanner` and `renderWithProviders` test helper.
- Manual integration: existing card-gen sessions can attach a Paper (drop-down picker on the upload screen "use existing paper" vs "upload new") — this is the bridge between Sessions and the library.

**Acceptance:**
- Upload a PDF → it appears in `/library` within 30s with chunks counted and embeddings computed.
- `/library?search=...` returns relevant rows.
- ~80% test coverage on the new code (matches M5's standard).
- Pre-existing sessions remain functional.

### R2 — RAG core + Explain affordance

**Goal:** `/api/v1/rag/query` works; per-card "Explain" surfaces a non-streaming answer with citations.

**Deliverables:**
- `POST /api/v1/rag/query` body: `{query, paper_id?, top_k?}` (defaults `paper_id=null`, `top_k=3` if paper_id else `top_k=8`).
- Retrieval: embed `query` via `EMBEDDING_CONFIG`, KNN search via `sqlite-vec`. Apply user_id and (optional) paper_id filters at SQL.
- Generation: citation-first prompt template. Output is structured: `{answer: str, citations: [{chunk_id, paper_id, page_ref}, ...]}`. **Non-streaming in R2**; streaming arrives in R4.
- Frontend: "Explain" expansion below each card on `ReviewPage`. Calls `/rag/query` with the card's source `paper_id`. Renders answer + citation chips. Click a citation chip to open a side-panel passage view.
- Test coverage: golden fixture of a small corpus + a small set of (query, expected-chunk-id) pairs in `tests/rag/test_retrieval_golden.py`.

**Acceptance:**
- Click Explain on a card from a paper with embeddings → response in ≤ 5s including LLM call.
- Retrieval recall ≥ 70% on the golden fixture (acknowledged-rough metric).
- Citations actually correspond to chunks in the response (validated post-hoc against `citations[i].chunk_id` existing in retrieved set).

### R3 — Ask Library page + streaming + UX polish

**Goal:** F2 page works; F1's Explain is streaming.

**Deliverables:**
- Frontend Ask Library page at `/ask`. Search input → calls `/rag/query` without `paper_id`. Results grouped per paper (citations are aggregated by `paper_id` server-side). Synthesis answer at top.
- SSE streaming on `/api/v1/rag/query` via FastAPI `StreamingResponse`. Same response shape, but `answer` arrives as a stream of token chunks; `citations` is finalized at end-of-stream and sent as a final SSE event.
- Frontend uses `fetch` + `ReadableStream` (NOT TanStack Query — its native v5 SSE support is limited; documented as such in the integration critique). Reading state managed via `useState + useEffect`.
- "Regenerate" affordance on the Explain panel — re-issues the call, since retry isn't possible mid-stream.
- One added `learning-docs/` entry covering streaming + retry interaction patterns.

**Acceptance:**
- TTFT on F1 Explain ≤ 2.5s p95 across a benchmark of 10 cards on a paper of ~50 pages.
- Ask Library returns top-paper grouping + synthesis within 5s for a 200-word answer.
- Streaming gracefully degrades to non-streaming when the SSE connection fails (`EventSource.onerror` → fallback to a single non-streaming call with the same body).

### R4 — Hardening + "Find related papers" button

**Goal:** the lightweight version of Flow 3, plus the polish items the critiques flagged.

**Deliverables:**
- Per-card "Find related papers" button. Calls `/rag/query` with the card's front+back as the query and no `paper_id` filter. Returns top-3 papers (deduplicated from chunk-level results).
- `EMBEDDING_CONFIG`'s connect/request timeouts wired from settings (mirroring M3's `LLM_REQUEST_TIMEOUT_SECONDS` pattern).
- Bit-quantization toggle in `EMBEDDING_CONFIG` (off by default) — technical critic flagged that bit-quantization is the only way sqlite-vec stays sub-15ms at 100K vectors; we make it available without flipping it on.
- M2's deferred Cycle-1 finding #14 long-since handled, but a final audit pass on encoded URLs across the new endpoints.
- Notion + learning-docs closeout entries.

---

## Surveys still needed before /decompose

The brainstorm + critiques resolved enough that the technical landscape is clearer, but three axes still warrant `/survey`-quality investigation before we lock decisions into the roadmap.

### Survey 1 — Streaming protocol + retry composition

**Question:** SSE vs. WebSocket vs. polling for FastAPI streaming RAG → React 19 + TanStack Query consumer. Tenacity composition with streaming. TanStack Query v5 streaming patterns (or why we deliberately don't use it).

**Why we need this:** Integration critic (Critical findings #2, #3) and Technical critic (Critical finding #1) both flagged streaming + retry as undefined. Build-cost flagged TanStack Query's lack of SSE support. We can't write R3/R4 phased plans without a position.

### Survey 2 — Embedding model + vector index at >50K vectors

**Question:** Confirm `text-embedding-3-small` at full 1536 dims for the RAG-query case (NOT the card-dedupe case the prior `SURVEY.md` addressed). At what corpus size per user does sqlite-vec flat search stop being sub-15ms? Does bit-quantization preserve recall well enough at this scale? When should we switch to HNSW? Multilingual coverage if Zotero (v1.5) brings non-English papers.

**Why we need this:** The prior SURVEY's 512-dim truncation and "100K vectors at 1-5 ms" claim was contradicted by technical critic's benchmark citations (1536-dim at 100K = 105ms). We need a defensible answer or the latency budget for R2/R3 is wrong.

### Survey 3 — Citation grounding pattern

**Question:** How does the answer carry citations? Three approaches: (a) structured JSON output with `citations: [{chunk_id, page}, ...]`, (b) inline markdown like `[Smith et al., p.3]` with post-hoc validation, (c) Anthropic's native [citations API](https://docs.anthropic.com/en/docs/build-with-claude/citations) for Claude calls — automatic citation IDs returned alongside the answer. Trade-offs: streamability, validation cost, fidelity, UX.

**Why we need this:** Product-ux raised hallucinated-citation failure mode as a HIGH severity finding. Integration critic flagged that this interacts with streaming. The choice constrains the prompt template and the frontend rendering.

---

## Out of scope for V1 (durably listed)

| Item | Why deferred | Earliest target |
|---|---|---|
| Zotero Web API integration | High effort, auth + attachment + sync semantics, no webhooks | v1.5 |
| Zotero local API (desktop running) | Requires desktop app running, fragile | v2 |
| Concept extraction (LLM, NER, clustering, or taxonomy) | All 4 options need their own /survey; user's stated intent met by Flow 3-lite ("Find related papers") | v1.5 |
| Inter-paper concept graph visualization | Speculative product value at this scale | v2 |
| Multi-query / query-decomposition retrieval | Costly per call; marginal lift at this corpus size | v2 |
| Reranker (Cohere/Voyage/local cross-encoder) | Marginal lift below 10K vectors per user; cost not justified | v2 |
| Multi-user (auth, per-user vector spaces) | Schema is forward-compatible (user_id columns); endpoint isolation is its own milestone | v2 |
| Migration framework (Alembic) | Codebase uses raw `CREATE TABLE IF NOT EXISTS`; first real schema migration in R0 is the forcing function | v1.5 |
| Router migration (`createBrowserRouter` + data loaders) | Independent benefit; coupling it to RAG would slow both | v1.5 |

---

## What `/decompose` should produce

After Surveys 1–3 settle the open axes, `/decompose` operates on the V2 + survey outputs to produce `ROADMAP-RAG.md`. The decomposition should mirror M1-M7's format (knowledge map with Foundation/Equip/Absorb/Elevate, per-milestone deliverables/criteria, status table).

Foundation gate items (to be checked off under autonomous mode):
- "Why streaming + retry don't compose" (one-paragraph familiarity).
- "Sessions vs. Papers lifecycle" (read the schema, sketch the FK story).
- "Citation-first vs. inline citation trade-off" (depends on Survey 3 outcome).

The Knowledge Map's Equip/Absorb/Elevate items track 1:1 with the milestones above.

---

## Process notes

- Each survey runs as a parallel agent (single message, multiple `Agent` tool uses). All agents at `model: "opus"` (=Opus 4.7 in current env) per the user's hard rule.
- After surveys, consolidate findings into `RAG-DECISIONS.md` (one page, table-per-axis with the chosen option + a one-line rationale).
- `/decompose` produces `ROADMAP-RAG.md`.
- Per-milestone closeout protocol applies: impl agent → review-loop agent (2× `/team-critique` + `/critique-fix`) → branch push → PR surface for user merge → Notion journal entry → learning-docs touch.
- Branch naming: `feature/rag-r{N}-<short-name>` for each milestone.
- PRs surface the GitHub URL after `git push -u`; merge is the user's via web UI (since `gh` CLI is unauthenticated in this environment and direct push to main is correctly classifier-blocked).
