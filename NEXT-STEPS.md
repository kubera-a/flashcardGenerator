# Next Steps — flashcardGenerator

After the M1–M7 autonomous improvement loop closed (commits `eb6caab..080f180`), this file consolidates **improvements still on the table** and **new feature avenues worth exploring**. Findings come from `FINAL-CRITIQUE.md`, the seven `REVIEW-m{N}-*.md` documents, the two `CRITIQUE-m{6,7}*.md` files, and the original `ROADMAP.md` "Elevate" section.

The point of this doc is to give the cumulative deferred work a single durable home — `FINAL-CRITIQUE.md` flagged that ~30 deferrals were scattered across 8 documents with no index.

---

## A. Improvements (sharpen what we already have)

Ordered by impact × cheapness ratio (do the high-leverage cheap ones first).

### A1 — Documentation drift fixes (cheap, high visibility)

| # | Finding | Where | Severity |
|---|---|---|---|
| A1.1 | `ROADMAP.md` Status table (lines 417–425) still shows every milestone "Not started" — the most visible stale doc in the loop | `ROADMAP.md:417` | **Medium-High** |
| A1.2 | `learning-docs/02-two-ingestion-paths.md` is a pre-M2/M3 snapshot — `_call_anthropic_with_pdf` cited at line 230 (now 347), code snippets show removed `params.get("model", "<literal>")` fallbacks and the inline import M2 already moved | `learning-docs/02-two-ingestion-paths.md:32, 67` | **Medium** |
| A1.3 | `docs/decisions/0001-llm-provider-strategy.md:42` says retries are "hand-rolled `time.sleep(5)` + recursive call" — actual implementation is tenacity | `docs/decisions/0001-...md:42` | **Medium** |
| A1.4 | `docs/decisions/0004-frontend-stack.md:68` cites `backend/main.py:52-63` for CORS — actual lines are 64–73 (M3 + M4 shifted them) | `docs/decisions/0004-...md:68` | Low |
| A1.5 | ADRs document "current state" but were written at M1 and not refreshed by later milestones — needs an "ADR refresh" step in future closeouts | All 4 ADRs | Low (process) |

**Why these matter:** ADRs are the single biggest signal new contributors look at to understand "why did you choose X." Drift here actively misleads.

### A2 — Production-correctness improvements

| # | Finding | Where | Severity |
|---|---|---|---|
| A2.1 | Tenacity `_RETRY_LLM` retry policy misses `OverloadedError`, `ServiceUnavailableError`, `DeadlineExceededError` — the M2 REVIEW called these out as production-correct but M2 shipped only `RateLimitError`. They are *siblings* of `InternalServerError` in the SDK MRO, not subclasses | `modules/llm_interface.py:53-68` | **Medium-High** |
| A2.2 | Pre-existing `tests/test_modules.py::TestPDFProcessor::test_clean_text` is `xfail(strict=False)` — known regex bug in `modules/pdf_processor.py::clean_text` (join-then-split collapse), not yet fixed | `modules/pdf_processor.py` | Medium |
| A2.3 | 13 npm-audit vulnerabilities reported during M6 install (7 moderate, 6 high). Not necessarily test-runner-actionable, but worth `npm audit fix --force` and re-running tests | `frontend/package-lock.json` | Medium |
| A2.4 | `CardEditor.tsx` uses 4 separate `useState` for the edit/reject FSM — collapse to `mode: 'view'\|'editing'\|'rejecting'` to make impossible states impossible (M7 Cycle 2 finding #5, deferred) | `frontend/src/pages/review/CardEditor.tsx:28-33` | Low |
| A2.5 | `ReviewHeader.tsx` has 14 props with parallel `is*`/`on*` arrays — pass mutation-shaped objects in next pass (M7 Cycle 1 finding #4, deferred) | `frontend/src/pages/review/ReviewHeader.tsx` | Low |
| A2.6 | `App.tsx`'s `new QueryClient()` has no `staleTime`/`gcTime`/global `onError` — defaults make every component refetch aggressively (M7 Cycle 1 finding #9, deferred) | `frontend/src/App.tsx:9` | Low |
| A2.7 | `ReviewHeader.tsx:117-124` uses `window.confirm()` — same UX class as the `alert()`s M7 removed; replace with an in-app modal (M7 Cycle 1 finding #12, deferred) | `frontend/src/pages/review/ReviewHeader.tsx:117` | Low |

### A3 — Test-coverage gaps (the deliberately deferred ones)

| # | Finding | Where | Severity |
|---|---|---|---|
| A3.1 | `backend/services/session_service.py` (867 lines) is the only backend service without dedicated tests — explicitly skipped in M5 because of size; needs its own milestone-sized effort | `backend/services/session_service.py` | High (latent) |
| A3.2 | `backend/api/v1/sessions.py` upload routes (lines 65–87, ~40% of file) and `export.py` AnkiConnect routes are intentionally not covered — coverage is 40.6% / 36.9% on those two routers | `backend/api/v1/{sessions,export}.py` | Medium |
| A3.3 | No end-to-end integration tests across the full pipeline (PDF upload → preview → generate → review → export) — every layer has unit tests, but no test exercises the seams | `tests/` | Medium |
| A3.4 | `pdf_service.extract_chapters` (lines 60–91) has 0% line coverage — building a PDF with bookmarks in pure Python is awkward with PyPDF2; consider switching to `pypdf` or pre-built fixture PDFs | `backend/services/pdf_service.py:60-91` | Low |

### A4 — Architectural Elevate items (originally deferred per `naive-first` ROADMAP convention)

| # | Item | Source |
|---|---|---|
| A4.1 | **Strategy-pattern provider abstraction** — replace `if self.provider == "openai"...` branching in `LLMInterface` with a `LLMProvider` protocol + `OpenAIProvider` / `AnthropicProvider` subclasses. Cleaner extension to a third provider; cleaner unit-test surface. | ROADMAP Elevate (post-M2) |
| A4.2 | **`pydantic_settings.BaseSettings`** — replace the `os.getenv` dance in `config/settings.py` with typed settings + auto-`.env` loading + validation. Especially valuable as the env-var count grows. | ROADMAP Elevate (post-M3) |
| A4.3 | **`structlog`** — JSON-by-default, context-binding, dev-mode pretty-printing. Replaces stdlib formatting once log debugging becomes a recurring pain. | ROADMAP Elevate (post-M4) |

### A5 — Process improvements for future loops

| # | Observation | Recommendation |
|---|---|---|
| A5.1 | Doc drift is concentrated in artifacts written *before* the refactors (ADRs at M1, learning-docs at pre-loop) | Add an explicit "ADR refresh" step to per-milestone closeout, parallel to the Notion entry / learning-doc check |
| A5.2 | `/phased-plan-auto` over-invests in planning for documentation milestones (M1 timed out at 110 min having only frozen the spec; M3 timed out during reporting after work was done) | When the deliverable is mostly markdown, prefer direct execution from a frozen spec rather than re-running the full skill |
| A5.3 | The `/team-critique` → `/critique-fix` → `/team-critique` → `/critique-fix` double loop **caught a real bug introduced by Cycle 1 fixes in 3 of 3 milestones** (M5: docstring example raising KeyError; M6: HIGH-severity build regression; M7: behavioral route-state regression) — the protocol has justified itself empirically | Keep it for milestone-sized work; consider whether smaller PRs (sub-milestone) could skip it |
| A5.4 | The implementation agent flagged "judgment calls" in its report each time, and those flags routinely became Cycle 1 findings — useful signal | Formalize the "Implementer's flags" → reviewer-priority handoff in the agent prompt template |

---

## B. New feature avenues (where new value lives)

These are not improvements to existing code — they're directions the product could go. Each has multiple valid technical approaches and would itself benefit from a `/survey` if pursued.

### B1 — User-facing capabilities

| # | Avenue | Why it might matter | First survey question |
|---|---|---|---|
| B1.1 | **Vector search for "find similar cards"** — semantic dedupe of generated cards + "show me cards related to this topic" on the review screen | The core value prop is "make Anki cards from PDFs"; users will accumulate hundreds of cards across sessions. Without similarity search, they re-generate near-duplicates. | What's the right embedding model + vector store combo for ~hundreds-to-low-thousands of cards per user, single-user mode, minimal new infra? |
| B1.2 | **In-app practice mode with spaced repetition** | Currently the system *generates* cards then exports to Anki. If it also *quizzes*, it competes with Anki — bigger market, bigger scope. | SM-2 vs FSRS algorithm, browser-only vs server-tracked review history, integration with existing `data/` storage. |
| B1.3 | **Voice/audio cards** (TTS for pronunciation, especially for language learning) | One of Anki's biggest use cases is language. Auto-generated TTS audio per card would set this generator apart. | OpenAI TTS vs ElevenLabs vs local Piper/Coqui-TTS; single-shot generation vs lazy-on-review; storage in `data/` vs CDN. |
| B1.4 | **Multi-language / i18n** for the UI itself | The system handles non-English source PDFs but the UI is English-only. | i18next vs FormatJS vs simple key-value JSON; how to handle RTL languages on the review screen. |
| B1.5 | **Browser extension** to grab cards from web pages | Removes the "PDF first" friction — copy a paragraph, generate cards directly. | Manifest V3 + content script + native messaging vs "send selection to API" model. |
| B1.6 | **Image-to-flashcard** for textbook screenshots | Many users take photos of textbook pages rather than buying digital copies. | Anthropic native vision (already wired) vs OCR (Tesseract / cloud OCR) preprocessing. |
| B1.7 | **PDF annotation export** — generate cards specifically from highlighted/annotated regions | Users who already annotate would prefer to focus the generator on flagged content. | PDF annotation parsing libraries; mapping annotations to page regions; native Anthropic PDF support already handles full pages. |

### B2 — Architectural / platform avenues

| # | Avenue | Why it might matter | First survey question |
|---|---|---|---|
| B2.1 | **Multi-user accounts + per-user data isolation** | Currently single-user. If the system is shared (family, study group), it needs auth + isolation. | OAuth (Auth0/Supabase) vs roll-your-own JWT; per-user SQLite vs shared Postgres; row-level security patterns. |
| B2.2 | **Real-time collaboration on shared decks** | Study groups want to add/edit cards together. | Yjs/Liveblocks/CRDT vs server-mediated WebSockets; conflict-resolution strategy for concurrent edits to the same card. |
| B2.3 | **Anki Connect bi-directional sync** (currently export-only) | If a user edits a card in Anki, the source-of-truth diverges silently. Bi-directional sync would let users edit anywhere. | Pull-based polling vs push-based AnkiConnect actions; conflict-resolution UI. |
| B2.4 | **Plugin / pipeline architecture** for custom processors | E.g., a user wants to add a "translate to Mandarin" pipeline step before generation. | Hook-based vs DAG-based; how plugins access `LLMInterface`. |
| B2.5 | **Public deck sharing / marketplace** | Users could publish their generated decks (with attribution) for others to clone. | Static site (Cloudflare Pages) vs dynamic (FastAPI public endpoints + DB). |
| B2.6 | **Card auto-tagging via LLM** (a small structural step that makes everything else easier) | Tags drive the deck organization in Anki; users currently set them manually. | One-shot at generation time vs lazy-on-export; tag namespace governance. |
| B2.7 | **Production observability** (metrics + tracing, not just logging) | Currently no Prometheus / OpenTelemetry; harder to diagnose latency in production. | OTel + Tempo/Jaeger vs Prometheus + Grafana; instrumentation library choice. |

---

## What to survey next

Of the above, **B1.1 (vector search for similar cards)** is the most natural single-question survey:

- **Tightly scoped** — one technical decision (embedding + index + storage stack)
- **Multiple valid approaches** with clear tradeoffs (local vs hosted, in-process vs separate service)
- **Bounded by the existing stack** (Python + FastAPI + SQLite, no infra ambitions)
- **Directly improves the core value prop** without requiring a product pivot

A `/survey` on B1.1 will produce `SURVEY.md` with a comparison table the user can reason from. Other avenues remain candidates for future loops.

---

## C. RAG v1 deferrals (consolidation from R0–R4 review cycles + FINAL-CRITIQUE-RAG)

Added 2026-05-12 after the RAG v1 arc closed. Per FINAL-CRITIQUE-RAG.md's recommendation, this section is the **single durable home** for every deferral surfaced during R0–R4 — was previously spread across 13 documents.

### C1 — Production-correctness gaps that survived the arc

| # | Item | Source SHA / file | Severity |
|---|---|---|---|
| C1.1 | **Bit-quantization v1.5 backfill cron** — `chunk_embeddings_bit` is populated only when the flag is on at insert time. The R4 fix added a startup warning + per-query fallback to the float path, but a non-empty existing corpus is never backfilled when the flag is flipped. Need: a CLI script (or backend admin endpoint) that walks `chunks` and rewrites `chunk_embeddings_bit` rows; a follow-up "warning clears" check. | `REVIEW-R4-hardening.md` §12, `backend/services/rag_service.py` `_retrieve_bit_quantized` | **High** |
| C1.2 | **REVIEW-R2-explain.md was never produced** — R2 (citation-first JSON, `validate_citations`) is the most consequential RAG milestone and is the only one without an audit-trail REVIEW doc. The other four milestones (R0/R1/R3/R4) each have one. Author retroactively from `git log feature/rag-r1-ingestion..feature/rag-r2-explain` + the two CRITIQUE docs. | FINAL-CRITIQUE-RAG.md CRITICAL-2 | **High** |
| C1.3 | **REVIEW docs frozen pre-Cycle-2** — every R{N} REVIEW.md's "Completed at" SHA predates its final Cycle-2 commit by 2–3 commits. They never got refreshed after the closeout protocol's review cycles. Add a closeout step that refreshes the REVIEW's commit list + acceptance-criteria table after both cycles. | FINAL-CRITIQUE-RAG.md HIGH-1 | Medium-High |
| C1.4 | **`embedding_status='pending'` recovery loop** — R0 promised a cron-driven backfill for chunks whose embedding API call failed. The status column exists; the backfill code was never written. Land a `scripts/backfill_pending_embeddings.py` or a startup-hook. | `RAG-DECISIONS.md` §2.2 Lifecycle, `backend/db/models.py:Chunk.embedding_status` | Medium |
| C1.5 | **N+1 in `_paper_to_response` lazy-load over `paper.chunks`** — at page_size=20 → 21 queries per list call. Documented in R1 Cycle-1 #4, deferred. Eager-load with `selectinload` or aggregate into a single query. | R1 Cycle 1 #4 | Medium |

### C2 — Cross-cutting documentation drift (must fix before any RAG branch merges)

| # | Item | Location | Action |
|---|---|---|---|
| C2.1 | `docs/decisions/0001-llm-provider-strategy.md:42` still says "hand-rolled `time.sleep(5)` + recursive call" — pre-tenacity narrative, never refreshed. | `docs/decisions/0001-llm-provider-strategy.md:42` | Rewrite the retry paragraph to describe `_RETRY_LLM` + the post-iter-A expanded exception tuple. |
| C2.2 | `ARCHITECTURE.md` db schema section doesn't mention `papers`, `chunks`, `chunk_embeddings`, or any RAG endpoints. | `ARCHITECTURE.md` §db schema (around line 244) | Add a paragraph + Mermaid diagram covering the RAG schema. |
| C2.3 | `RAG-DECISIONS.md:67` mutated `'zotero'` → `'manual'` despite the doc's preamble forbidding silent drift. The change was intentional (R1 shipped `'manual'`); the preamble was simply not honored. | `RAG-DECISIONS.md:67` (already updated; record process gap) | Add a "Revision Log" section to RAG-DECISIONS.md mirroring `ROADMAP.md`'s pattern. |
| C2.4 | `REVIEW-R4-hardening.md` references constants and code that pre-date the Cycle-2 fixes (e.g., `PAPER_ID_OVERFETCH_MAX = 400` vs shipped 600; pre-cycle-2 `getErrorMessage` body). | `REVIEW-R4-hardening.md:275, 459-477` | Refresh both sections to match shipped code. |

### C3 — Frontend production-readiness gaps

| # | Item | Location | Severity |
|---|---|---|---|
| C3.1 | **`useMutation` lacks AbortSignal in pagination loop** — `frontend/src/pages/ReviewPage.tsx` Card→Paper bridge loop doesn't honor unmount; up to 49 wasted requests on mid-loop navigation. | `frontend/src/pages/ReviewPage.tsx` | Medium |
| C3.2 | **AskLibrary scope UI** — when `paper_id=null` the user has no visual confirmation they're querying the whole library. Surface a "scoped to library" chip. | `frontend/src/pages/AskLibraryPage.tsx` | Low |
| C3.3 | **RelatedPapersChip popover doesn't re-fetch on card edit** — if the user edits a card's text, the related-papers query is stale. | `frontend/src/pages/review/RelatedPapersChip.tsx` | Low |
| C3.4 | **CitationPanel passage view doesn't fetch the full chunk text** — currently uses the LLM's `quote` field directly. R3's PaperDetailPage should expand this. | `frontend/src/pages/review/ExplainPanel.tsx` `CitationPanel` | Low |

### C4 — Test-fixture and golden-corpus quality

| # | Item | Location | Severity |
|---|---|---|---|
| C4.1 | **`golden_corpus.py` keyword-basis embedding is too easy** — 100% recall@3 on synthetic queries; doesn't honestly defend the 70% bar. Land a hand-labelled 30-50 query/chunk pair fixture using real OpenAI embeddings (gated behind `RUN_INTEGRATION_TESTS=1`). | `tests/rag/golden_corpus.py` | Medium |
| C4.2 | **No integration test exercises real OpenAI embeddings** — every test mocks `EmbeddingInterface.embed`. If the actual SDK shape changes, our tests stay green. Add one opt-in integration test. | `tests/rag/test_retrieval_golden.py` | Low |
| C4.3 | **`db_engine` fixture mirrors `init_db()` DDL by hand** — drift risk: if production `init_db` evolves, the test fixture won't auto-track. Make the fixture import + invoke the production code instead. | `tests/conftest.py` | Low |

### C5 — Architectural "Elevate" items (still deferred from M1–M7 ROADMAP)

| # | Item | Original deferral SHA | Notes |
|---|---|---|---|
| C5.1 | **Strategy-pattern provider abstraction** for `LLMInterface` | ROADMAP M2 Elevate | More valuable now that R0 added a streaming variant — the `if self.provider == "openai"` branches in both methods are starting to bite. |
| C5.2 | **`pydantic_settings.BaseSettings`** for `config/settings.py` | ROADMAP M3 Elevate | Even more relevant now: R0 added `EMBEDDING_CONFIG`, R4 added more env vars. The `os.getenv` count is climbing. |
| C5.3 | **`structlog`** for the backend | ROADMAP M4 Elevate | R3's streaming codepath is hard to debug with stdlib `logger.info` — JSON-structured fields would help correlate session → retrieve → generate. |
| C5.4 | **`session_service.py` (867 lines) refactor + tests** | M5 deferred | Still the biggest single test gap. |
| C5.5 | **Anthropic native citations API (A3)** for Anthropic streaming | RAG-DECISIONS §2.3, SURVEY-rag-citations | Activate when `provider=anthropic` AND hallucinations are reported. |

### C6 — Process improvements for future loops

| # | Observation | Recommendation |
|---|---|---|
| C6.1 | **8 consecutive milestones** (M5, M6, M7, R0, R1, R2, R3, R4) had Cycle 2 catch a real bug introduced by Cycle 1. This is not noise. | Add an explicit Cycle 1 sub-step: "for each fix, list 2–3 adjacent code paths that share the same pattern, and add a regression test for each." Compresses the catch into Cycle 1 and halves `/team-critique` cost per milestone. Per FINAL-CRITIQUE-RAG §"Empirical observations". |
| C6.2 | **Review-loop agents consistently stop after Cycle 1's `/team-critique`** — every single one in this loop (M6, M7, R0, R1, R2, R3, R4) needed a SendMessage push to complete the protocol. | Either (a) change the `/team-critique` skill so it doesn't return control after writing CRITIQUE.md, or (b) write a wrapper skill `/review-loop-x2` that orchestrates `/team-critique` + `/critique-fix` × 2 internally. |
| C6.3 | **REVIEW docs froze pre-Cycle-2** every time. The closeout protocol's review cycles run AFTER the implementation agent writes REVIEW.md. | Make REVIEW refresh part of the Cycle-2-fix commit, not the implementation agent's responsibility. |

### Merge-order for the 7 open PR branches (per FINAL-CRITIQUE-RAG)

The branches must merge in this order; every branch was rooted off the previous + the research bundle. Verified via `git merge-base`.

1. `fix/post-loop-doc-drift-and-tenacity` — **MUST go first**. Resolves the CRITICAL-1 from FINAL-CRITIQUE-RAG: the `_RETRY_LLM` tuple expansion (`OverloadedError`, `APITimeoutError`, etc.). The RAG arc was rooted off main BEFORE this fix landed, so R0–R4 ship without it unless this branch merges first.
2. `feature/rag-papers-research` — the planning docs (BRAINSTORM, critiques, surveys, RAG-DECISIONS, ROADMAP-RAG).
3. `feature/rag-r0-pre-work` — substrate.
4. `feature/rag-r1-ingestion` — Library + ingestion.
5. `feature/rag-r2-explain` — RAG core + Explain.
6. `feature/rag-r3-streaming` — SSE + Ask Library.
7. `feature/rag-r4-hardening` — Find-related-papers + hardening.
8. *(this branch)* `feature/rag-arc-closeout` — FINAL-CRITIQUE-RAG.md + this NEXT-STEPS update.

After merge, **rebase** any future RAG branches over the merged main so they inherit the iter-A `_RETRY_LLM` expansion.
