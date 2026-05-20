# Conversation summary — autonomous improvement loops (2026-05-09 → 2026-05-20)

This document summarizes a multi-day autonomous-loop session on the flashcardGenerator repo. The work spans two distinct arcs (M1–M7 code-quality loop, then R0–R4 RAG v1 build-out) plus an inter-arc iteration A doc-drift/tenacity PR. Each arc used the same protocol: `/decompose` → `/learning-docs` → per-milestone `/phased-plan-auto` (impl) → `/team-critique` ×2 + `/critique-fix` ×2 (review loop) → branch push.

This file is **the single landing page** for the work — if you read only one thing, read this. It maps every artifact to where it lives, what PR to merge to land it, and what's deferred.

---

## TL;DR

**9 PR branches are pushed and awaiting your merge.** All branches are linear (each rooted off the previous) so they must merge in order. Recommended merge order at the bottom of this doc.

Across the two arcs:
- Backend tests grew **14 → 308 + 1 xfailed** (+294).
- Frontend tests grew **0 → 91** (+91).
- Backend coverage grew **(pre-test-arc) → 83.3%**.
- ~95 commits across all branches.

**Empirical finding** (saved to `~/.claude/.../memory/feedback_cycle1_blast_radius.md`): 8 consecutive milestones (M5, M6, M7, R0, R1, R2, R3, R4) had Cycle 2 of the double-review protocol catch a real bug introduced by Cycle 1's fixes. The protocol's value is now data, not theory.

---

## Arc 1 — M1–M7 code-quality loop (2026-05-09)

Goal: take the existing flashcardGenerator codebase (Python FastAPI + React/TS, generates Anki cards from PDFs) from "works but smells" to "maintainable + tested + documented."

### Milestones (closed)

| # | Milestone | Final commit | One-line outcome |
|---|---|---|---|
| Pre | ROADMAP + learning-docs | `eb6caab`, `9de395d` | 7 milestones planned, 16 concept docs (~5,000 lines) |
| M1 | Architectural docs | `a6cb0d5` | `ARCHITECTURE.md`, expanded `FLOW.md`, 4 ADRs in `docs/decisions/`, README "Documentation" section, 6 Mermaid diagrams |
| M2 | LLM interface refactor | `692a2c6 → ff5d96d` | `tenacity` retries, `_extract_json_from_response` helper, typed SDK exceptions, multi-fence JSON bug fixed, 9 new unit tests |
| M3 | Centralize config | `9cbab6b → 1f21579` | All model strings + CORS origins + LLM timeouts via `config/settings.py`, `.env.template` updated |
| M4 | CLI consolidation + logging | `a6506e7 → 41ebb81` | Deleted root `main.py`, replaced 6 `print()`s with logger, wired `dictConfig(LOGGING_CONFIG)` at module-load |
| M5 | Backend test coverage | `da06abd → 3c853d7` | `conftest.py` + 137 passing tests, 77.2% coverage. Double review loop caught 21 findings (cycle 2 caught 7 introduced by cycle 1). |
| M6 | Frontend test scaffolding | `88ee023 → 17891b9` | vitest + RTL, 17 frontend tests, render-with-providers helper. Cycle 2 caught a HIGH build regression (`AxiosRequestConfig` typed wrong). |
| M7 | Frontend polish | `f7d4196 → 080f180` | ReviewPage 604→260 lines (split into 3 sub-components), ErrorBoundary, ErrorBanner replaces 7 `alert()`s. Cycle 2 caught a behavioral route-state regression. |
| Final M | Cumulative `/critique` | `88aa107` | 11 cross-milestone findings (ROADMAP Status table never updated, tenacity exception list incomplete, etc.) |

### Survey

After M1–M7 closed, ran `/survey` on "vector search for similar cards" → `SURVEY.md` recommending `text-embedding-3-small` + `sqlite-vec` + flat KNN as the minimal-viable combo. This survey became foundational for the RAG arc later.

### All M1–M7 work currently lives on **local main** ahead of origin/main

> ⚠️ This is important — origin/main is still at `80a597e` (the pre-loop state). All M1–M7 commits are on local main (ending at `88aa107`) but were never pushed because the per-milestone work happened before the user explicitly asked for PR workflow. If you want to land M1–M7 on origin/main, you'll need to either push main directly OR cherry-pick into a series of PR branches retroactively. Iteration A onward IS on proper PR branches.

---

## Iteration A — Doc-drift + tenacity exception expansion (2026-05-11)

After the FINAL-CRITIQUE-M1-M7 pass flagged drift and a tenacity gap, this small PR addresses:

- **A1.1** ROADMAP Status table refreshed from "Not started" → completion markers per milestone
- **A1.2** `learning-docs/02-two-ingestion-paths.md` line citations + code snippets fixed (had pre-M2/M3 snapshots)
- **A1.3** ADR `0001-llm-provider-strategy.md` retry description updated (hand-rolled sleep → tenacity)
- **A1.4** ADR `0004-frontend-stack.md` CORS line citations corrected
- **A2.1** **`_RETRY_LLM` tuple expanded** to include `OverloadedError`, `InternalServerError`, `APITimeoutError`, `APIConnectionError` for both SDKs + 3 new tests covering retry-success and no-retry-on-auth-error paths

**PR:** `fix/post-loop-doc-drift-and-tenacity` — **MUST merge first** to land the `_RETRY_LLM` expansion (FINAL-CRITIQUE-RAG flagged this as CRITICAL-1 because the RAG arc was rooted off main BEFORE this fix landed).

URL: https://github.com/kubera-a/flashcardGenerator/pull/new/fix/post-loop-doc-drift-and-tenacity

---

## Arc 2 — RAG v1 build-out (2026-05-11 → 2026-05-12)

Goal: add a Retrieval-Augmented-Generation system over uploaded PDFs so users can ask questions of their library and get cited answers. Two surfaces: per-card "Explain" affordance, standalone "Ask Library" page.

### Pre-implementation research (one PR, doc-only)

Branch: `feature/rag-papers-research`. URL: https://github.com/kubera-a/flashcardGenerator/pull/new/feature/rag-papers-research

Contents:
- `BRAINSTORM.md` v1 + 4 parallel `/team-critique` outputs (product-UX, technical, build-cost, integration angles, all opus 4.7)
- `BRAINSTORM-V2.md` synthesizing the critiques — scope trimmed: **Zotero deferred to v1.5, concept-extraction deferred to v1.5, Flows 1+2 collapsed to one endpoint**
- 3 parallel `/survey` outputs covering streaming, embedding + index, citation grounding (`SURVEY-rag-*.md`)
- `RAG-DECISIONS.md` locking the answers per axis
- `ROADMAP-RAG.md` (573 lines) from `/decompose` — R0 through R4 with knowledge map

### Five implementation milestones (one PR each)

| # | Milestone | Branch | Outcome |
|---|---|---|---|
| R0 | Pre-work substrate | `feature/rag-r0-pre-work` | `LLMInterface.stream_generate_completion` for both providers (pre-stream retry only), `EMBEDDING_CONFIG` + `EmbeddingInterface`, `sqlite-vec 0.1.9` wired via SQLAlchemy connect-event listener, `Paper`/`Chunk` ORM with `user_id NOT NULL DEFAULT 1`, `chunk_embeddings vec0[1536]` virtual table, idempotent `init_db()`, two bench scripts. Cycle 2 caught FK cascade not honored on vec0 + datetime TZ asymmetry. |
| R1 | Ingestion + Library page | `feature/rag-r1-ingestion` | `POST /api/v1/papers` (PDF + .bib + metadata-only), `GET /papers` paginated list, `LibraryPage.tsx`. Reuses existing `pdf_processor.segment_content` + `markdown_processor`. Cycle 2 caught rollback path with no test exercising mid-INSERT failure. Pre-R2 bug found: `pdf_processor.clean_text` destroyed `\n\n` (fixed in R2 P0). |
| R2 | RAG core + Explain | `feature/rag-r2-explain` | `POST /api/v1/rag/query` (non-streaming JSON), citation-first prompt template, server-side validation of every `citation.chunk_id` against retrieved set, `ExplainPanel.tsx` + `CitationPanel`, golden retrieval test fixture. Cycle 1 caught CRITICAL: `retrieve()` didn't filter by `embedding_status='ready'`. Cycle 2 caught: "adversarial" golden queries still scored 100% recall (paraphrase shared keywords). |
| R3 | Streaming + Ask Library | `feature/rag-r3-streaming` | `POST /api/v1/rag/query/stream` (SSE via `sse-starlette`), `@microsoft/fetch-event-source` consumer, `AskLibraryPage.tsx`, ExplainPanel streaming + JSON fallback + Regenerate, learning-doc on streaming+retry composition. Cycle 1 caught CRITICAL: `except anthropic.APIStatusError:` was unreachable for `RateLimitError`/`InternalServerError` (subclass shadow). Cycle 2 caught: `isActive()` guard landed inside `runStream` but not the sibling `runFallbackJsonQuery`. |
| R4 | Hardening + Find-related-papers | `feature/rag-r4-hardening` | `POST /api/v1/papers/related` with score aggregation, `RelatedPapersChip.tsx`, `USE_BIT_QUANTIZATION` flag plumbed (companion vec0_bit table with 3× rescore, off by default), embedding timeouts wired from settings, R3 deferred polish absorbed. Cycle 1 caught CRITICAL: bit-quant populate gap (ingestion writes only to `chunk_embeddings`, not `chunk_embeddings_bit`) — fix is startup warning + per-query fallback. Cycle 2 caught: `init_db`'s `USE_BIT_QUANTIZATION` captured at import vs `rag_service`'s function-call pattern (asymmetric); startup-warning code had zero test coverage. |

### Final cumulative critique + deferrals consolidation

Branch: `feature/rag-arc-closeout`. URL: https://github.com/kubera-a/flashcardGenerator/pull/new/feature/rag-arc-closeout

- `FINAL-CRITIQUE-RAG.md` (16 findings: 2 CRITICAL, 4 HIGH, 6 MED, 4 LOW)
- `NEXT-STEPS.md` gains a **"C. RAG v1 deferrals"** section consolidating ~25 R0–R4 deferrals previously spread across 13 documents

The CRITICALs from FINAL-CRITIQUE-RAG:

1. `_RETRY_LLM` exception tuple missing `OverloadedError` + `APITimeoutError`. Fixed on `fix/post-loop-doc-drift-and-tenacity@9a246eb` but RAG arc was rooted off main BEFORE that fix landed. Merge order resolves this.
2. `REVIEW-R2-explain.md` was never written — R2 (the most consequential RAG milestone) is the only milestone without an audit-trail REVIEW doc. Tracked in NEXT-STEPS §C1.2.

---

## Recommended merge order

Each branch was rooted off the previous (verified via `git merge-base`), so they must merge in this order:

1. **`fix/post-loop-doc-drift-and-tenacity`** ← **MUST go first** (resolves CRITICAL-1 above)
2. `feature/rag-papers-research` (planning docs)
3. `feature/rag-r0-pre-work` (substrate)
4. `feature/rag-r1-ingestion` (Library + ingestion)
5. `feature/rag-r2-explain` (RAG core + Explain)
6. `feature/rag-r3-streaming` (SSE + Ask Library)
7. `feature/rag-r4-hardening` (Find-related + bit-quant flag)
8. `feature/rag-arc-closeout` (FINAL-CRITIQUE + NEXT-STEPS update)
9. `docs/conversation-summary` (this document)

After merging the chain, **rebase any future RAG work over main** so it inherits the iter-A `_RETRY_LLM` expansion. Each subsequent branch will need `git rebase main`.

> Note: This list excludes M1–M7 because that work is on **local main only**, not on a pushed branch. To land M1–M7 on origin/main, you'll need a separate decision: either push main directly (40+ commits at once, no PR review) OR cherry-pick into a series of retro-PR branches (heavyweight).

---

## What's deferred to v1.5+

The full consolidated list is in `NEXT-STEPS.md §C` (RAG v1 deferrals). High-leverage items:

- **C1.1 Bit-quantization v1.5 backfill cron** — without it, flipping `USE_BIT_QUANTIZATION=true` on an existing corpus surfaces the runtime warning + falls back to float forever.
- **C1.2 Author REVIEW-R2-explain.md retroactively** from `git log feature/rag-r1-ingestion..feature/rag-r2-explain` + the two CRITIQUE-r2 docs.
- **C5.1 Strategy-pattern provider abstraction** for `LLMInterface` — more valuable now that R0 added a streaming variant.
- **C5.2 `pydantic_settings.BaseSettings`** — env-var count is climbing; this is the natural simplification.
- **C5.5 Anthropic native citations API (A3)** — activate when `provider=anthropic` AND hallucinations are reported.

Lower-priority items (frontend AbortSignal gaps, golden corpus calibration, test-fixture drift risk, etc.) are also listed in `NEXT-STEPS.md §C2-C4`.

---

## Process learnings (saved to memory for future loops)

Three feedback memories were written during this loop:

1. **`feedback_cycle1_blast_radius.md`** — 8 consecutive milestones had Cycle 2 catch real bugs introduced by Cycle 1. Cycle 1 reviewers focus on the cited site, not the blast radius. Mitigation: explicit Cycle 1 sub-step requiring 2–3 adjacent code paths + regression tests per fix.
2. **`feedback_review_loop_handoff.md`** — every spawned review-loop supervisor agent stops after Cycle 1's `/team-critique` and presents findings to parent, even with explicit instructions not to. Workaround: SendMessage push. Durable fix: wrap the protocol in a custom `/review-loop-x2` skill.
3. **`feedback_per_milestone_closeout.md`** (written earlier) — codifies the per-milestone protocol the user requested: code-review loop ×2, update learning-docs, write Notion journal entry.

The user's existing memories on Opus 4.7-only sub-agents and parallel subagent teams were also reinforced through 8 successful applications.

---

## Where to find each artifact

| Artifact | Branch | Path |
|---|---|---|
| Original ROADMAP (M1–M7) | local main only | `ROADMAP.md` |
| M1–M7 REVIEW docs | local main only | `REVIEW-m{2..7}-*.md` |
| FINAL-CRITIQUE for M1–M7 | local main only | `FINAL-CRITIQUE.md` |
| Iter-A fixes | `fix/post-loop-doc-drift-and-tenacity` | All `learning-docs/`, `docs/decisions/`, `ROADMAP.md`, `modules/llm_interface.py` |
| BRAINSTORMs + critiques | `feature/rag-papers-research` | `BRAINSTORM.md`, `BRAINSTORM-V2.md`, `CRITIQUE-brainstorm-*.md` |
| Surveys | `feature/rag-papers-research` | `SURVEY-rag-*.md` |
| RAG decisions + roadmap | `feature/rag-papers-research` | `RAG-DECISIONS.md`, `ROADMAP-RAG.md` |
| R0–R4 REVIEWs + CRITIQUEs | each milestone's branch | `REVIEW-R{N}-*.md`, `CRITIQUE-r{N}*.md` |
| Final RAG critique | `feature/rag-arc-closeout` | `FINAL-CRITIQUE-RAG.md` |
| Consolidated deferrals | `feature/rag-arc-closeout` | `NEXT-STEPS.md` (§C section) |
| This summary | `docs/conversation-summary` | `CONVERSATION-SUMMARY.md` |

---

## Notion journal entries

Three daily journal pages were created in the user's Notion Journal database (`b7710ef5-3c15-4c97-aacc-cc96c2d7763a`):

- **@May 9, 2026** (`35bc8e12-54d6-81d5-b8b8-f3cf5933fb9b`) — covers ROADMAP+learning-docs, M1, M2, M3, M4 + the structured-logging learning-doc realignment
- **@May 10, 2026** (`35bc8e12-54d6-81ce-adeb-d31ecca31587`) — covers M5, M6, M7, FINAL-CRITIQUE for M1–M7, SURVEY for vector-search, NEXT-STEPS write-up
- **@May 12, 2026** (`35dc8e12-54d6-8154-850d-e8fd490db7aa`) — covers the entire RAG arc (research bundle, R0–R4, FINAL-CRITIQUE-RAG, NEXT-STEPS consolidation)

Each entry includes commit SHAs + the cycle-2-catches-cycle-1-bug findings that justified the double-review protocol.

---

## How to use this document

1. **Start by merging `fix/post-loop-doc-drift-and-tenacity`** — small, safe, contains the `_RETRY_LLM` expansion the rest of the chain depends on.
2. Walk the chain top-to-bottom. Each PR is small enough to review on its own; together they tell a coherent story.
3. After all 9 PRs merge, the resulting main will have RAG v1 fully shipped. Run `pytest -q` and `npm --prefix frontend run build` to confirm; both should be green.
4. If you want to pick up where this left off, `NEXT-STEPS.md §C` is the authoritative v1.5 backlog.
