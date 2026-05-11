# Critique: BRAINSTORM.md (Build-Cost & Scope Lens)

Scope: `BRAINSTORM.md` proposes RAG + paper library + Zotero + concept linking as one cohesive subsystem. Read against the precedent of M1-M7 (each a 1-3 day single-developer effort with AI assistance, ~1 file or service shipped per milestone) and the deferred work in `NEXT-STEPS.md`. The brainstorm's `## What v1 must deliver` lists **6 items** plus "nice-to-have" deferrals — that's roughly the size of *the entire M1-M7 loop*. This critique pushes back on scope and surfaces hidden costs.

---

## Top 3 cost recommendations (ship Monday)

1. **Cut Zotero from v1 entirely.** It is the textbook "looks 1-day, actually 1-week" trap (auth flows, attachment storage variants per account type, sync semantics, large-PDF download timeouts). Manual PDF upload into the library covers ~90% of the value of Zotero for v1. Flow 4 ("Import library from Zotero") is the easiest deletion that loses no user-visible RAG capability. Defer to v2; ship the `.bib` upload fallback before Zotero Web API.
2. **Cut concept linking (Axis 5 + Flow 3) from v1.** The brainstorm itself flags it as TBD — "options to compare" lists 4 mutually-incompatible techniques (LLM extraction, NER, clustering, taxonomy mapping). That's not a 1-milestone scope; that's a `/survey` of its own followed by 2-3 milestones. The chip UI on cards is a nice demo but adds no value the RAG flows don't already provide via citation. Move to v2.
3. **Collapse Flows 1 and 2 into one endpoint.** Both are "retrieve N chunks → stream LLM answer with citations." The only difference is the corpus filter (`WHERE paper_id = ?` vs. no filter). The brainstorm draws them as separate endpoints (`/rag/explain` vs. `/rag/ask`) but the code is identical apart from a single filter clause. One endpoint, one frontend component (parameterized by scope), one set of tests.

These three cuts roughly halve the v1 surface area without removing the differentiator (RAG-grounded explain + library search).

---

## Proposed milestone sketch — trimmed v1 (4 milestones)

Following the M1-M7 precedent: each milestone is a 1-3 day `/phased-plan-auto` session producing one cohesive PR.

| # | Milestone | One-line scope |
|---|---|---|
| **M8** | **Library schema + ingestion** | `Paper` table, `Chunk` table, `card_embeddings`-style virtual `chunk_embeddings` via `sqlite-vec` (reusing the `SURVEY.md` decision); upload endpoint that persists a PDF as a Paper independent of any Session; embed-on-write with pending-queue fallback per `SURVEY.md` § 6.4. No new UI yet — verify via CLI. |
| **M9** | **Unified RAG endpoint + Library page** | One `POST /rag/query` endpoint with optional `paper_id` filter (covers Flows 1+2). Citation-first prompt. Server returns retrieved chunks + LLM answer. New `LibraryPage.tsx` lists papers (title/year/source). Defer streaming — return full JSON first. |
| **M10** | **"Explain card" affordance + streaming** | Button on ReviewPage triggers `/rag/query?paper_id=<card.source_paper>`. Add SSE streaming behind a feature flag (see hidden-cost watchlist #3). Inline expansion below the card (cheapest UI option per Axis 7). |
| **M11** | **Ask Library page + citations UX** | `AskLibraryPage.tsx` reusing the M10 streaming component. Citations expand to show passage. "Generate cards from synthesis" reuses existing card-gen pipeline. |

**Total: 4 milestones, ~8-12 days of solo+AI effort, no concept linking, no Zotero, no Flow 3.**

The brainstorm's full scope (all 6 musts + concept linking + Zotero) is more honestly **10-12 milestones**, not 4. Sketched: M8 (schema), M9 (chunking pipeline), M10 (embedding/retrieval), M11 (RAG endpoint), M12 (Library page), M13 (Explain affordance), M14 (Ask Library page), M15 (concept extraction), M16 (concept linking UI), M17 (Zotero adapter), M18 (Zotero sync UX), M19 (streaming polish). The brainstorm's "v1 must" is ~6 of those; "nice-to-have" is the other ~6. That is not v1, that is a quarter of work.

---

## Defer list (explicit v2)

Cut from v1, do not re-litigate in M8-M11 scope review:

- **Zotero Web API integration** (Flow 4 / Axis 6) — defer the whole adapter. Document `.bib` upload as fallback if a user asks before v2.
- **Concept extraction + linking** (Flow 3 / Axis 5) — defer entirely. The brainstorm hand-waves "technique TBD via `/survey`" — that *is* the warning sign.
- **Concept chips on cards / concepts tab on library page** — depends on the above.
- **Reranker** (Axis 3 option) — at <10K chunks (validated by `SURVEY.md`) flat retrieval is fine. Don't add Cohere/Voyage rerank in v1.
- **Query decomposition + multi-query retrieval** (Axis 4 options) — the brainstorm correctly defers these; lock it.
- **Auto-sync from Zotero on schedule** — depends on Zotero.
- **Inter-paper visualization (graph view)** — already in nice-to-have; keep it there permanently unless usage data demands.
- **Per-card "rewrite this card" affordance** triggered from Explain output (mentioned in Flow 1 narrative) — net-new feature dressed up as a side benefit. Defer.
- **Multi-user schema columns** (Open Question #6) — `SURVEY.md` § 6.3 already says scope-by-user-id from day one. Apply that pattern; don't re-design the schema for multi-user in v1.

---

## Hidden-cost watchlist (estimates likely wrong)

Items where the brainstorm's implicit "1 day" is actually 3-7 days. Listed in decreasing severity.

1. **Zotero attachment download.** The brainstorm says "downloads them" in one bullet. Real cost: Zotero attachments live in 3+ backends (ZFS / WebDAV / Zotero hosted storage, with the latter capped at 300 MB free per user). API key auth differs from OAuth attachment access; expired keys mean silent failures; large PDFs (>100 MB textbooks) hit timeouts on the standard requests library and need streamed downloads. Plus rate limits (~120 req/min). **Easily 1 week of engineering, not 1 day.** This alone justifies cutting Zotero from v1.
2. **PDF chunking with figures.** The brainstorm assumes chunking is "Axis 1, pick a strategy." Reality: each PDF lib has different failure modes — PyMuPDF (`fitz`) gives best layout but is AGPL-licensed (re-check before shipping); PyPDF2 already in the codebase silently mangles two-column papers; the Anthropic-native path stores no text, so chunking-from-native means re-extracting on the side and reconciling page numbers. The codebase already ships `pdf_image_extractor.py` — reuse it, but expect 2-3 days of "the chunks don't align with the page citations" debugging.
3. **SSE streaming through React + TanStack Query.** TanStack Query has **no first-class SSE support** as of v5 — you can integrate it via `useQuery` + a manual `EventSource` consumer, but the cache-invalidation/refetch model fights you. Several teams end up bypassing TanStack Query entirely for SSE and using a vanilla `useEffect`-driven `EventSource`. Plan on a half-day spike, then a 1-2 day spike-to-prod conversion. **Mitigation: ship M9 with non-streaming JSON first; add streaming in M10 behind a flag.**
4. **Schema migration story.** The codebase has *no migration framework* — `backend/db/database.py` uses raw `CREATE TABLE IF NOT EXISTS`. Adding `papers`, `chunks`, `concepts`, `chunk_embeddings` (virtual), `concept_chunks`, `concept_cards`, `zotero_sync_state` is a 6-7 table addition. `SURVEY.md` § 11's "Cross-cutting risks" already flags this. Plan to either (a) accept "delete `cards.db` on schema change" for v1, or (b) introduce Alembic — but Alembic itself is a 1-2 day milestone.
5. **`sqlite-vec` test-fixture loading.** Each test DB connection must explicitly `enable_load_extension()` and load the `vec0` extension. The existing `tests/conftest.py` uses in-memory SQLite via SQLAlchemy — the extension load needs an `@event.listens_for(Engine, "connect")` hook. Skipping this means every embedding test silently no-ops. `SURVEY.md` § 11 flags this; budget half a day to wire it correctly.
6. **Streaming + retry interaction.** `_RETRY_LLM` (M2) wraps non-streaming calls. Streaming responses can fail mid-stream (network drop, rate limit on token N+1) and tenacity's retry-on-exception model doesn't cover "we already sent 200 tokens to the client." Need a new `_RETRY_LLM_STREAM` policy, or design the protocol so the client retries from the last citation. **Adds ~1 day to M10.**
7. **Citation grounding correctness.** "Citation-first" pattern (Axis 4) is straightforward to prompt but hard to *verify* — LLMs hallucinate citation numbers that don't match retrieved chunks. Need a post-generation validator that strips invalid `[p.N]` markers. Production RAG systems iterate on this for weeks. Plan a v1 version that allows hallucinated citations through and logs them; defer hard validation to v2.

---

## Reuse-vs-new matrix

For each new component in `BRAINSTORM.md` § Components:

| Component | Status | One-line rationale |
|---|---|---|
| `LLMInterface` for RAG generation | **Reuse existing** | Brainstorm says "We may add a `stream_generate` variant" — that's an extension, not a duplicate. `_RETRY_LLM` covers retries. |
| `pdf_service` for ingestion | **Reuse existing** | Already extracts pages, encodes to base64, generates thumbnails. The "Paper upload" path is `pdf_service.process_pdf_async` rewired to persist a `Paper` row instead of a `Session` row. |
| `markdown_processor` for ZIP path | **Reuse existing** | If the library ingests markdown-ZIP papers, the existing `process_zip` is the path. |
| `pdf_processor.segment_content` for chunking | **Extend existing** | `modules/pdf_processor.py:144` already implements fixed-size chunking (`CHUNK_SIZE`). Don't duplicate. Extend with overlap + page-number tracking. The "Knowledge Service" should call this, not reinvent it. |
| `session_service` | **Reuse existing** | Brainstorm correctly says "a session refers to a paper but lifecycle differs." Treat `Paper` as a new model, not a session subclass. No change to `session_service`. |
| `prompt_service` / `prompt_evolution_service` | **Reuse existing** | Out of scope for RAG. The prompt for RAG synthesis is a new prompt, registered through the existing `prompt_service`. |
| Embedding client | **Build new** | `embedding_interface.py` per `SURVEY.md` § 11 MS-V1. Mirror the structure of `LLMInterface`. Don't crowd it into `LLMInterface` — different retry policy, different rate limits. |
| `sqlite-vec` integration | **Build new** | One-time wiring in `backend/db/database.py` (load extension, create virtual table). Survey already specifies. |
| `Knowledge Service` (retrieve + RAG gen) | **Build new** | Genuinely new. Should be a thin service that composes existing pieces (embed → KNN → assemble prompt → call `LLMInterface.stream_generate`). ~150-250 lines. |
| `Concept Service` | **DO NOT BUILD (v1)** | Per cut #2 above. |
| `Zotero Adapter` | **DO NOT BUILD (v1)** | Per cut #1 above. |
| `Paper`, `Chunk` SQLAlchemy models | **Build new** | Net-new tables. Schema is the cheap part — migration is the cost (watchlist #4). |
| `concepts`, `concept_chunks`, `concept_cards` tables | **DO NOT BUILD (v1)** | Per cut #2. |
| `zotero_sync_state` table | **DO NOT BUILD (v1)** | Per cut #1. |
| `ReviewPage` Explain panel | **Extend existing** | One new component dropped into M7's already-split `ReviewPage`. Lean on the M7 sub-components (`CardEditor`, `ReviewHeader`) — there's now room for an `ExplainPanel`. |
| `LibraryPage`, `AskLibraryPage` | **Build new** | Two new pages, ~200 lines each. Use TanStack Query patterns established in M6/M7. |
| Streaming SSE endpoint | **Build new** | Net-new. Watchlist #3. |
| `LLM_CONFIG` extension for embedding model | **Extend existing** | M3 precedent — add `EMBEDDING_CONFIG` block to `config/settings.py`. Trivial. |

**Net summary:** Of ~17 components in the brainstorm, **8 reuse existing**, **3 extend existing**, **6 build new** — *if* you cut Zotero and concepts. If you don't cut, add 4-5 more "build new" rows.

---

## Parallelization map

Milestones that could run as parallel agents in a multi-PR workflow (no dependencies between them) vs. those that must be sequential:

```
M8 (schema + ingestion)
    │
    ├─── must complete first; everything else reads chunks
    │
    ▼
    ┌───────────────────────────────────────────┐
    │ M9 (RAG endpoint)         can run         │ ◄── these two are
    │ Library page UI           in parallel     │     independent: one is
    └───────────────────────────────────────────┘     backend, one is frontend
                  │
                  ├─── M9 must land before M10/M11 (they depend on the endpoint)
                  ▼
    ┌───────────────────────────────────────────┐
    │ M10 (Explain affordance)  can run         │ ◄── both consume M9's
    │ M11 (Ask Library page)    in parallel     │     endpoint; both add
    └───────────────────────────────────────────┘     a new frontend surface
```

**Sequential constraint:** M8 → (M9-backend, M9-frontend split) → (M10, M11).

**Parallel opportunity 1:** Inside M9, the RAG endpoint (backend) and the Library page UI (frontend reading the `/api/v1/library/items` endpoint M8 already shipped) have no shared files. Two agents, one PR each.

**Parallel opportunity 2:** M10 and M11 both build new frontend pages that consume the same RAG endpoint. They share zero files (different page components, different route registration). Two agents, two PRs, can merge in either order.

**Hard sequential:** M8 must land before any other work — the schema and ingestion path are the substrate. The brainstorm's component diagram correctly shows everything sitting on top of "Storage layer," and that is exactly the milestone that has no parallel opportunities.

---

## Flow-cut justification (which user flow to drop)

Per the task prompt's question #9 ("which of the 4 user flows is most likely unused after a month"):

**Cut Flow 3 ("Concept → papers").** Rationale:

- It requires concept extraction (Axis 5) which is the highest-uncertainty axis in the brainstorm.
- Its value is largely *also delivered by Flow 2* — clicking a concept chip and getting "papers that cover RLHF" returns the same papers that "Ask Library: what is RLHF?" would surface, just via a different entry point.
- The chip UI on the review screen adds visual clutter; the in-context "Explain this card" affordance (Flow 1) is more discoverable.
- Of the four flows, this one is the most "demo-friendly, daily-use-suspect" — looks great in a screenshot, but a user reviewing cards is in a focused cognitive mode and won't click side affordances.

Flow 4 (Zotero) is the other obvious cut, but for cost reasons (hidden-cost watchlist #1), not usage reasons. Keep Flow 1 and Flow 2 — they're the RAG core; cutting either guts the whole vision.

---

## Concept linking: defend or refute (prompt question #6)

**Verdict: refute that it belongs in v1.** Concept linking (Axis 5) is the highest-cost, lowest-clarity component in the brainstorm. Three reasons:

1. **The brainstorm itself can't pick a technique.** Axis 5 lists 4 options (LLM extraction, NER, clustering, taxonomy). They produce wildly different outputs and require different evaluation methodologies. This is not "pick the survey's recommendation"; it's "run an entirely separate survey." `SURVEY.md` took one milestone of `/survey` time to settle vector-search choices on three orthogonal axes. Concept extraction has comparable depth.
2. **The output is hard to evaluate.** Vector search has objective metrics (P@k, recall). Concept extraction has no ground truth in this corpus. You will iterate on prompts for weeks without knowing whether you've improved or regressed.
3. **The user value is largely subsumed by Flow 2.** "What papers cover RLHF?" is a Flow-2 query. The unique value of explicit concept-mediation is the graph view (deferred to "nice-to-have" already) and disambiguation (Open Question #4 — itself an unsolved hard problem).

It is the natural v2. Reframe in BRAINSTORM v2 as "v2 promise: once we have N papers ingested via v1, the data substrate exists for concept extraction; we ship it as a follow-on."

---

## Zotero in v1: defend or refute (prompt question #7)

**Verdict: refute the "single-day adapter" framing.** Zotero is a multi-week project once the auth flows, attachment hosting variants, and sync semantics land. Concretely:

- API key per user is fine in single-user mode but does not survive the multi-user migration without rework (see `NEXT-STEPS.md` B2.1).
- Attachment hosting has at least 3 backends (Zotero hosted, WebDAV, ZFS) with different download mechanics and quota behaviors. The brainstorm says "downloads them" in one line.
- Sync semantics — "re-pull on demand or on a schedule; new items are auto-chunked" — requires diffing the Zotero item set against the local Paper set, handling deletes/renames/re-uploads, and re-embedding chunks on content change. That's a sync-engine, not an adapter.
- Rate limits: Zotero's API caps at ~120 req/min; a 200-item library could take 5+ minutes to ingest with no progress feedback unless you build streaming progress UI.
- `.bib` upload is genuinely 1-2 days and covers the "I have a library, give me the metadata" subset. Ship that in v1 if any library-import feature is needed; defer the Web API.

The brainstorm's own Open Question #5 ("sync a single collection, all collections, only items with a specific tag?") proves the point — these are product decisions, not implementation details, and resolving them adds milestones.

---

## Final framing

The brainstorm is a credible *vision* but a noncredible *v1*. The trim to 4 milestones (M8-M11) ships the RAG core — which is the genuinely novel and valuable capability — without the long-pole risks (Zotero auth, concept extraction uncertainty, streaming through TanStack Query). The deferred work in `NEXT-STEPS.md` is a healthy precedent: explicitly bumping items to v2 lets the loop close.

Two specific quotes from the brainstorm to push back on directly:

> "Building them as one cohesive subsystem is much cheaper than building two parallel ones."

True for the *shared infrastructure* (vector store, chunking, retrieval). False for the *user-facing surfaces* (concept linking and RAG-explain are not symmetric features; cutting one does not double the cost of the other). The brainstorm uses this framing to justify scope creep — resist.

> "Push back on every 'nice-to-have' being moved into v1."

The brainstorm's "must" list already pulled several nice-to-haves up. Re-check: "Library page showing all papers with title/year/source (upload vs. Zotero)" is a v2 framing dressed up as v1 — the "Zotero" half is what makes it v1-incompatible. Cut that half and the rest is M8+M9 trivially.
