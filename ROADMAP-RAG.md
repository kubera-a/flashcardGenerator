# Roadmap: RAG v1 over uploaded PDFs

## Goal

Ship a retrieval-augmented generation layer on top of the existing flashcard pipeline so users can (1) click "Explain" on any card and get a citation-grounded answer drawn from that card's source paper, and (2) ask free-form questions of their whole library on a dedicated `/ask` page. "Done" means:

- A user can upload a PDF (or `.bib`) at `/library`, see chunk count + embedding status, and search/filter their library.
- A user can click **Explain** on any card and get an answer in ≤ 5s with ≤ 2.5s p95 TTFT once streaming lands in R3, plus inline citation chips that open a passage view.
- A user can ask a free-form question at `/ask` and see grouped per-paper results with footnote-style citations.
- A user can click **Find related papers** on any card and see the top-3 papers most relevant to that card's content.
- Every citation server-side is validated against the retrieved chunk set (fail-fast on hallucinated `chunk_id`).
- Schema is forward-compatible with v1.5 multi-user (`user_id INTEGER NOT NULL DEFAULT 1` on every new table).
- ≥ 80% test coverage on new modules; golden retrieval fixture in place.
- Zotero, concept-extraction, and inter-paper graph viz are **out of scope** and listed durably as v1.5+ in this roadmap.

## Context

**Current state of repo (`feature/rag-papers-research`, clean working tree, off `main` at `88aa107`):**

- M1-M7 closed and merged (see `ROADMAP.md`): documentation, LLM interface refactor, config centralization, CLI consolidation + logging, backend tests at ~80%, frontend test scaffolding, frontend polish (ReviewPage split + `ErrorBanner`).
- Python 3.12+ FastAPI backend (`backend/`), React 19 + TypeScript + Vite frontend (`frontend/`).
- `modules/llm_interface.py` is deduplicated, uses typed SDK exceptions, and has bounded retry via `_RETRY_LLM`. **No streaming variant yet — added in R0.**
- `config/settings.py` exposes `LLM_CONFIG`, `BACKEND_CONFIG`, `LLM_REQUEST_TIMEOUT_SECONDS`, `LLM_CONNECT_TIMEOUT_SECONDS`. No `EMBEDDING_CONFIG` yet — added in R0.
- `backend/db/database.py` creates tables via raw `CREATE TABLE IF NOT EXISTS`. No Alembic. No `sqlite-vec` extension loaded yet — wired in R0.
- `tests/conftest.py` has in-memory SQLite, `TestClient`, mock LLM clients, `tmp_path` fixtures. RAG fixtures (`sqlite_vec_engine`, `mock_embedding_response`, `mock_anthropic_stream`, `tmp_paper`, `tmp_chunks`, `golden_corpus`) extend this in R0/R1/R2.
- Frontend has vitest + RTL + `renderWithProviders` from M6. Pages: `HomePage`, `UploadPage`, `ReviewPage` (split). No `/library` or `/ask` routes yet.
- Existing artifacts on this branch (research, not code): `BRAINSTORM.md`, `BRAINSTORM-V2.md`, 4 brainstorm critiques, 3 RAG surveys, **`RAG-DECISIONS.md`** (the locked decisions consolidating all of the above).

**Key constraints:**

- All decisions in `RAG-DECISIONS.md` are locked. Don't redo the survey work; if a decision needs to change, update `RAG-DECISIONS.md` in a new commit (the FINAL-CRITIQUE flagged ADR-vs-code drift as the loop's #1 process gap).
- Use the **endpoint inventory in `RAG-DECISIONS.md` §5 verbatim** and the **schema in §3 verbatim**.
- Sessions stay short-lived; Papers are long-lived. `papers.source_session_id` is a **nullable FK** — deleting either record doesn't destroy the other.
- Streaming uses **SSE via `fastapi.sse.EventSourceResponse`** (FastAPI 0.135+, falls back to `sse-starlette` if upgrade blocked). Frontend uses **`@microsoft/fetch-event-source`** (not native `EventSource` — that one can't do POST + headers).
- Embedding: **`openai.text-embedding-3-small` at full 1536 dims** (do NOT truncate to 512 — the prior `SURVEY.md` was about card-dedupe, not RAG-query). Index: **`sqlite-vec` flat KNN, float32**, co-located in `cards.db`. Bit-quantization stays behind `USE_BIT_QUANTIZATION` flag (off by default).
- Citation grounding: **A1 — structured JSON output** with `{answer, citations: [{chunk_id, paper_id, page, quote}]}`. Server fail-fasts on `chunk_id` not in retrieved set. Anthropic's native citations API (A3) is **deferred to v1.5**.
- Retry on streaming: **pre-stream-retry-only**. `_RETRY_LLM` wraps the request initiation; mid-stream errors surface to the UI which shows a **Regenerate** button.
- Must not regress M1-M7 acceptance criteria. Existing card-gen sessions remain functional throughout.

**Decisions made during decomposition:**

- **R0 is pre-work, not a feature milestone** — it lays substrate (streaming variant on `LLMInterface`, `EMBEDDING_CONFIG`, `sqlite-vec` extension, schema migration). Skipping R0 leaves every later milestone re-paying the substrate cost. It deliberately ships **nothing user-facing**.
- **R1 ships ingestion + Library page together** because either alone is half a vertical slice — uploading without a library to see the papers in is invisible; a library with no upload path is empty.
- **R2 is Explain-non-streaming** by design. Streaming adds enough complexity (SSE wiring, partial-JSON parsing on the frontend, mid-stream error surfacing) that bundling it into R2 would double the milestone's scope. The first version of Explain returns a complete `{answer, citations}` JSON; users see ≤ 5s latency and click Regenerate on error.
- **R3 adds streaming + the Ask Library page together** because both require the same SSE plumbing and the same `@microsoft/fetch-event-source` consumer. Doing them in separate milestones would mean implementing SSE twice or shipping streaming for Explain without exercising the multi-paper case where token-level streaming matters most.
- **R4 is hardening + Find-related-papers** because Find-related-papers is a single endpoint (no new prompt template — it just queries with the card's front+back as the query and returns top papers), so it's small enough to bundle with the polish items the critiques flagged.
- **`/library/:paper_id` (PaperDetailPage)** ships in **R1** if R1's scope allows, otherwise slides to **R3** with the Ask Library page. `/phased-plan-auto` will make the call when sizing R1.
- **R0 explicitly does not migrate to Alembic.** First migration is `CREATE TABLE` in `backend/db/database.py` like every other table, gated on `IF NOT EXISTS`. Alembic adoption is v1.5+ (per `BRAINSTORM-V2.md` deferred list).
- **Frontend router stays at the existing route-element pattern.** Migrating to `createBrowserRouter` + data loaders is its own milestone and is deferred to v1.5.
- **Each milestone follows the per-milestone closeout protocol:** impl agent → review-loop agent (2× `/team-critique` + `/critique-fix`) → branch push → PR surface → Notion journal entry → learning-docs touch. Branch naming: `feature/rag-r{N}-<short-name>`.

## Knowledge Map

### Foundation (learn before starting)

> **Gate:** RAG v1 builds on a working RAG-naive codebase (M1-M7). The Foundation list captures three concepts that are load-bearing across multiple R milestones — without them, R0 and R3 in particular will feel arbitrary. Each item is auto-checked under autonomous mode (per `RAG-DECISIONS.md` §10), since the surveys established and the user has internalized the rationale. Mark each item when you're confident — not memorization, but you could explain it to someone else in your own words.

#### Checklist

- [x] **Why pre-stream-retry-only is the only sane composition of tenacity + SSE** — You're ready when: you can explain in one sentence why `_RETRY_LLM` cannot wrap an async generator that has already started yielding bytes, and why "retry mid-stream" would require buffering the entire response (defeating streaming's purpose).
- [x] **Sessions vs. Papers lifecycle and the nullable FK pattern** — You're ready when: you can sketch on paper the case where a Session is deleted but its Paper survives (and why), the case where a Paper is deleted but the Session record stays (and why), and why both directions need `ON DELETE SET NULL` / `ON DELETE CASCADE` rather than tightly coupled deletion.
- [x] **Citation-first JSON validation: how the server fail-fasts on hallucinated chunk_ids** — You're ready when: you can describe the validation step in pseudocode: `retrieved_ids = {chunk.id for chunk in retrieved}; assert all(c["chunk_id"] in retrieved_ids for c in response["citations"])`, and why failing fast (rejecting the whole response) is better for v1 than partial filtering.

#### Concept details

<details>
<summary><strong>Why pre-stream-retry-only is the only sane composition of tenacity + SSE</strong> — load-bearing for R0 (streaming variant) and R3 (SSE endpoint)</summary>

**Why it's foundational:** The streaming variant on `LLMInterface` (R0) and the SSE endpoint (R3) both have to make a binary choice up front: where does the retry boundary live? Get this wrong and you'll either lose data mid-stream, double-stream to the client, or build a multi-second buffering layer that erases the whole point of streaming.

**Key things to understand:**
- `_RETRY_LLM` (from M2's tenacity adoption) wraps a callable that returns a value. An async generator does not "return" until it's exhausted — there is no value to retry on, only a stream that has already partially flushed to the client.
- Anthropic's SDK has a known bug where mid-stream errors return HTTP 200 with the error embedded in `exc.body['error']['type']` (per `SURVEY-rag-streaming.md` §Axis B). Classification has to read the body, not the status code.
- The user-facing affordance for mid-stream failure is the **Regenerate** button — UI-level retry, not transport-level retry. This is honest about the failure mode and avoids racing two streams.

**Resources:**
- `SURVEY-rag-streaming.md` §Axis B for the full retry-composition analysis.
- [Tenacity docs](https://tenacity.readthedocs.io/) — pull via Context7 if revisiting.
- [Anthropic Messages streaming docs](https://platform.claude.com/docs/en/build-with-claude/streaming) for the SDK's actual contract.

**Suggested approach:** Sketch the call stack of a streaming request before writing R0 code. Mark exactly where bytes have already been sent to the client. Any retry that crosses that line is unsafe.
</details>

<details>
<summary><strong>Sessions vs. Papers lifecycle and the nullable FK pattern</strong> — load-bearing for R0 (schema) and R1 (ingestion bridge)</summary>

**Why it's foundational:** A Session is the short-lived record of one card-generation run. A Paper is the long-lived record of an uploaded PDF that may be queried by Explain for months. The two have overlapping but distinct lifecycles, and naively coupling them (e.g., FK with `ON DELETE CASCADE` in either direction) destroys data the user expects to keep.

**Key things to understand:**
- `papers.source_session_id INTEGER REFERENCES sessions(id) ON DELETE SET NULL` — when a card-gen session is cleaned up, the Paper survives. The Paper just "forgets" which session originally uploaded it.
- `chunks.paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE` — chunks are existentially tied to papers; if the paper goes, chunks (and their embeddings) go with it.
- The same Paper may be referenced by zero, one, or many Sessions over time (the user re-runs card-gen on the same paper as prompts evolve).
- Multi-user is forward-compatible via `user_id INTEGER NOT NULL DEFAULT 1` on every new table — picked up automatically when v1.5 adds auth.

**Resources:**
- `RAG-DECISIONS.md` §3 for the verbatim schema.
- `BRAINSTORM-V2.md` lines 50, 78 for the lifecycle reasoning.
- Existing `backend/db/models.py` for the Session model to compare.

**Suggested approach:** Draw the FK diagram on paper before R0 implementation. Mark each FK with its `ON DELETE` action and walk through the four delete-direction cases.
</details>

<details>
<summary><strong>Citation-first JSON validation: how the server fail-fasts on hallucinated chunk_ids</strong> — load-bearing for R2 (retrieval + generation)</summary>

**Why it's foundational:** The product-UX critique flagged hallucinated citations as a HIGH-severity failure mode. The mitigation is structural: every `citation.chunk_id` the LLM emits must be in the set of chunks that were actually retrieved and shown to the LLM in the prompt. If it isn't, the response is rejected outright — no partial render, no warning chip, no "best effort" repair.

**Key things to understand:**
- Server collects `retrieved_chunk_ids: Set[int]` before calling the LLM.
- LLM returns `{answer, citations: [{chunk_id, ...}, ...]}` (A1 structured output).
- Server post-validates: `all(c["chunk_id"] in retrieved_chunk_ids for c in response["citations"])`. On miss → return HTTP 502 (upstream LLM hallucinated). Frontend shows "regenerate" affordance.
- This catches **set-membership hallucination** (the cited chunk wasn't shown to the model). It does **not** catch **semantic hallucination** (the cited chunk was shown but doesn't actually support the claim). Semantic checks are v1.5+.

**Resources:**
- `SURVEY-rag-citations.md` §Axis A1 for the full structured-output rationale.
- `SURVEY-rag-citations.md` §Axis B for the validation policy.
- `RAG-DECISIONS.md` §2.3 for the locked decision.

**Suggested approach:** Before R2 implementation, write the validator as a pure function with property-based tests (`hypothesis` if available) — it's small enough to TDD cleanly.
</details>

### Equip (just-in-time, per phase)

<details>
<summary><strong>sqlite-vec extension loading + flat KNN syntax</strong> — Milestone R0: vector index substrate</summary>

**Phase:** R0 — Pre-work
**Why now:** R1's ingestion writes embeddings, R2's retrieval queries them. R0 is the only milestone where you'll wire the extension into `database.py` and prove a trivial query works. Learning the syntax earlier is wasted context; learning it during R2 means R0's substrate is untested.

**Key things to learn:**
- Loading the extension: `conn.enable_load_extension(True); conn.load_extension(sqlite_vec.loadable_path())`.
- `CREATE VIRTUAL TABLE chunk_embeddings USING vec0(chunk_id INTEGER PRIMARY KEY, embedding float[1536])`.
- Flat KNN query: `SELECT chunk_id, distance FROM chunk_embeddings WHERE embedding MATCH ? AND k = ? ORDER BY distance`.
- Platform-conditional loading: the extension binary differs Linux/macOS/Windows; `sqlite_vec` Python package handles the path.

**Resources:**
- [sqlite-vec docs](https://github.com/asg017/sqlite-vec) — quickstart + Python integration.
- [sqlite-vec Python bindings](https://pypi.org/project/sqlite-vec/) — pull via Context7.
- `SURVEY-rag-embedding-index.md` §Axis B for the scaling rationale and bit-quantization escape hatch.
</details>

<details>
<summary><strong>Async generators in Python + Anthropic/OpenAI native streaming APIs</strong> — Milestone R0: <code>stream_generate_completion</code></summary>

**Phase:** R0 — Pre-work
**Why now:** R0 lands the streaming variant on `LLMInterface`. Both SDKs have native streaming APIs (don't chunk the final response yourself — that defeats the whole point). You need to know how to consume them as async iterators and re-emit as one unified stream.

**Key things to learn:**
- `async def stream_generate_completion(...) -> AsyncIterator[str]` — what `yield` from inside an `async def` does (it's an async generator, not a coroutine).
- Anthropic: `with client.messages.stream(...) as stream: async for text in stream.text_stream: yield text`.
- OpenAI: `stream = client.chat.completions.create(..., stream=True); async for chunk in stream: yield chunk.choices[0].delta.content or ""`.
- Anthropic SDK quirk: mid-stream errors return HTTP 200; classify via `exc.body['error']['type']`.

**Resources:**
- [Anthropic Messages streaming docs](https://platform.claude.com/docs/en/build-with-claude/streaming) — pull via Context7.
- [OpenAI chat completions streaming docs](https://platform.openai.com/docs/api-reference/chat-streaming) — pull via Context7.
- `SURVEY-rag-streaming.md` §Axis B for the retry composition.
</details>

<details>
<summary><strong>FastAPI <code>EventSourceResponse</code> + SSE wire format</strong> — Milestone R3: streaming endpoint</summary>

**Phase:** R3 — Ask Library page + streaming + UX polish
**Why now:** R3 is the first milestone with a streaming endpoint. R0 lays the streaming generator on `LLMInterface` but doesn't expose it over HTTP. Learning SSE syntax in R0 would mean nothing to plug it into; learning it during a phased-plan session for R3 is exactly when it pays off.

**Key things to learn:**
- `from fastapi.sse import EventSourceResponse` (FastAPI 0.135+). Fallback `from sse_starlette.sse import EventSourceResponse` if the upgrade is blocked.
- The wire format: each event is `data: <line>\n\n` (double newline terminator). Multi-line data uses one `data:` per line.
- Event types: `event: <name>` line before `data:` for non-default events (we use `event: citations` for the final citations payload).
- Heartbeats: send a comment line `: ping\n\n` every ~15s to keep proxies from closing the connection.

**Resources:**
- [FastAPI SSE docs](https://fastapi.tiangolo.com/advanced/server-sent-events/) — pull via Context7.
- [MDN SSE reference](https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events/Using_server-sent_events) for the wire format.
- `SURVEY-rag-streaming.md` §Axis A for the SSE vs WebSocket trade-off.
</details>

<details>
<summary><strong>@microsoft/fetch-event-source for POST + headers</strong> — Milestone R3: frontend streaming consumer</summary>

**Phase:** R3 — Ask Library page + streaming + UX polish
**Why now:** The native browser `EventSource` API is GET-only and doesn't support custom headers. The `@microsoft/fetch-event-source` polyfill papers over both limitations and works through `fetch`, which means it integrates cleanly with the existing axios client interceptors.

**Key things to learn:**
- `fetchEventSource(url, { method: 'POST', headers, body: JSON.stringify(...), onmessage: (ev) => ..., onerror: (err) => ..., onclose: () => ... })`.
- Differentiating message types via `ev.event` (default `message` for token chunks; `citations` for the final payload).
- `AbortController` for user-cancelled requests (Regenerate button).
- Safari/iOS quirks: `@microsoft/fetch-event-source` handles most, but smoke-test before R3 ships.

**Resources:**
- [@microsoft/fetch-event-source on npm](https://www.npmjs.com/package/@microsoft/fetch-event-source).
- `SURVEY-rag-streaming.md` §Axis C for the consumer-choice rationale.
</details>

<details>
<summary><strong>Partial-JSON parsing for streaming the <code>answer</code> field</strong> — Milestone R3: incremental render</summary>

**Phase:** R3 — Ask Library page + streaming + UX polish
**Why now:** R2 ships non-streaming (full JSON arrives at once — `JSON.parse` is fine). R3 streams the `answer` field incrementally, but the response is a JSON object, so the frontend has to be able to render a half-parsed `{"answer": "Multi-head atten` without exploding.

**Key things to learn:**
- The `answer` field is text-streamed; `citations` arrives as a separate `event: citations` SSE payload at end-of-stream (the locked decision).
- This **avoids** needing a full partial-JSON parser — the streaming endpoint emits raw text for `answer`, then a single complete JSON blob for `citations`.
- If a fallback to single-event streaming is needed later (e.g., providers that don't allow event customization), `partial-json` (npm) or `partial-json-parser` (pypi) are the production-grade options.

**Resources:**
- [partial-json on npm](https://www.npmjs.com/package/partial-json).
- `SURVEY-rag-citations.md` §Axis D for the dual-event design.
</details>

<details>
<summary><strong>Golden retrieval fixtures + recall@k measurement</strong> — Milestone R2: retrieval acceptance</summary>

**Phase:** R2 — RAG core + Explain affordance
**Why now:** R2 introduces retrieval. Without a golden fixture, "retrieval works" is unfalsifiable. The fixture pins down the small corpus you'll iterate against and gives you a number to defend the latency budget with.

**Key things to learn:**
- The shape: a small JSON file (`tests/rag/fixtures/golden_corpus.json`) with 10 chunks across 3 papers + a list of `(query, expected_chunk_id)` pairs hand-labeled by you.
- `recall@k = |retrieved_top_k ∩ expected| / |expected|` — for k=3, hand-labeled relevant chunks per query, count how many appear.
- The starting target is **70% recall@3** (per `RAG-DECISIONS.md` §8); calibrate during R2 implementation if it turns out to be too easy or too hard.

**Resources:**
- `SURVEY-rag-embedding-index.md` §Axis A for the recall expectations of `text-embedding-3-small`.
- [BEIR retrieval benchmarks](https://github.com/beir-cellar/beir) for the formal definitions if you want to go deeper (overkill for v1).
</details>

<details>
<summary><strong>Bit-quantization in sqlite-vec (50K-250K corpus escape hatch)</strong> — Milestone R4: hardening</summary>

**Phase:** R4 — Hardening + Find-related-papers
**Why now:** R4 makes the bit-quantization toggle available behind `USE_BIT_QUANTIZATION` (off by default). At v1 corpus sizes (≤ 50K chunks per user) the flat index is plenty fast; the toggle is a forward-compatible escape hatch the technical critic insisted on.

**Key things to learn:**
- Bit quantization stores 1 bit per dimension (1536 bits = 192 bytes per vector instead of 6 KB at float32). Recall@10 preserved at 98.47% (Qdrant's number, calibrate on our corpus).
- The pattern: store the bit-quantized vector in a `vec0_bit` companion table; do 3× rescore on retrieval (fetch 3k candidates by bit-distance, then re-rank top k with float32 distance from the full vector).
- The trigger to flip the flag is a measured p95 query latency > 30ms or corpus growth past 50K chunks per user.

**Resources:**
- `SURVEY-rag-embedding-index.md` §Axis B for the recall analysis and rescore strategy.
- [Qdrant binary quantization benchmarks](https://qdrant.tech/articles/binary-quantization/) for the production reference.
</details>

### Absorb (picked up by doing)

<details>
<summary><strong>How the embedding cost adds up under naive synchronous embed-on-ingest</strong> — encountered in R1 while testing PDF upload</summary>

**Where you'll encounter it:** R1 — when you upload your first 50-page paper and wait for embeddings to complete before the API returns.
**What to notice:** A 50-page paper at ~500 tokens per chunk and ~100 chunks total = 100 embedding API calls, each ~300ms = 30s wall-clock before the upload "completes" on the user's screen. This is why `embedding_status='pending'` exists in the schema — fail-soft so the upload returns quickly and a cron backfills failures.

**Signs you're learning it:**
- You catch yourself wanting to batch the embedding requests (which is right — OpenAI's API takes an array up to 2048 inputs in one call).
- You realize the upload UX needs a "Embeddings pending — X of Y complete" indicator and that this is what `embedding_status` is for.
- You start thinking about whether ingestion should be async-queued (Celery? Background tasks?) and conclude that for v1's scale, sync-with-status-fallback is fine.
</details>

<details>
<summary><strong>The mid-stream error surface, in practice</strong> — encountered in R3 when an Anthropic call fails 300ms into a streaming response</summary>

**Where you'll encounter it:** R3 — when you test streaming under realistic network conditions or trigger a rate limit mid-stream.
**What to notice:** Pre-stream-retry-only means the client will see a partial answer with no citations, then an `event: error` SSE event, then the connection closes. The Regenerate button is the only recovery path. The UX needs to communicate "this answer is incomplete — click Regenerate" rather than silently leaving the half-answer on screen.

**Signs you're learning it:**
- You realize the half-answer state needs its own UI treatment (greyed out? struck through? warning banner above?).
- You appreciate why `_RETRY_LLM` was deliberately kept off the streaming path — wrapping it would have meant double-streaming.
- The Regenerate button feels honest rather than clunky, because the alternative (silent retry) would have been worse.
</details>

<details>
<summary><strong>Citation chip rendering vs. footnote rendering, and why they're different surfaces</strong> — encountered in R2 (chips) and R3 (footnotes)</summary>

**Where you'll encounter it:** R2 — when you render citation chips inline below an Explain answer. R3 — when you render footnote-style citations grouped by paper on the Ask Library page.
**What to notice:** The same `citations` array drives two visually distinct treatments. Explain (single paper) wants chips clustered tightly under the answer. Ask Library (multi-paper) wants footnotes grouped per paper at the bottom, because the user is comparing sources rather than referencing one.

**Signs you're learning it:**
- You stop trying to write one render component that handles both — instead you ship a `CitationChips` (R2) and a `CitationFootnotes` (R3) with a shared `<CitationContent>` for the expandable passage view.
- The passage-view side-panel is the same component in both cases (good reuse), but the entry-point chrome differs.
- You catch yourself wanting to add a "view source paper" link to chips on the Ask Library page, which suggests cross-pollination — write a third treatment if the affordance is materially different, otherwise resist.
</details>

<details>
<summary><strong>The Sessions↔Papers join, in practice</strong> — encountered in R1 when the upload screen offers "use existing paper" vs. "upload new"</summary>

**Where you'll encounter it:** R1 — when you wire the bridge between card-gen sessions and the new Papers table.
**What to notice:** The "use existing paper" path means a Session is created with `source_session_id` set on an existing Paper — but only on the Paper, not on the Session. The Session itself doesn't carry a `paper_id` FK (intentionally — Sessions predate Papers and adding the column would migrate every existing row). Instead, you query `papers WHERE source_session_id = ?` to find the Paper a Session generated.

**Signs you're learning it:**
- You stop wanting to add `paper_id` to Sessions and accept the asymmetric pointer.
- You realize the dropdown on the upload screen is fetching `GET /api/v1/papers` and the picked `paper_id` is wired through to `papers.source_session_id` after the Session creates.
- You appreciate why the FK is nullable — historic Sessions (pre-R1) will have no Paper, and that's fine.
</details>

### Elevate (appreciate after building)

<details>
<summary><strong>HNSW (libsql DiskANN / DuckDB-VSS / Qdrant local)</strong> — after Milestone R4 · <code>naive-first</code></summary>

**After milestone:** R4 — Hardening + Find-related-papers
**Strategy:** `naive-first` *(default — sqlite-vec flat KNN is v1's index; HNSW is a v2 migration when corpus growth demands it)*.

**Naive approach:** sqlite-vec flat KNN, float32, in-process with the cards.db. At ≤ 50K chunks per user, query latency is sub-15ms on M1 hardware (Garcia 2024 benchmark; R0's one-shot bench on the user's actual hardware confirms before R2 commits the budget).
**Production approach:** HNSW index (graph-based ANN) in a system that supports it — libsql DiskANN (newest entrant, still beta), DuckDB-VSS (mature, requires DB swap), or Qdrant local (separate process, gRPC client).
**Why it matters:** Flat KNN is O(N) per query. At 250K vectors per user, you're at 50-80ms per query, which eats the latency budget. HNSW is sub-millisecond at the same scale with ~95-99% recall.

**The gap:**
- Flat KNN doesn't scale past ~250K chunks per user without rescore tricks.
- sqlite-vec's HNSW is not GA in 0.1.9 (March 2026) — the upgrade requires either waiting or moving the index out of sqlite.
- Each HNSW option has different operational stories: DiskANN adds a libsql dependency, DuckDB-VSS replaces the DB entirely, Qdrant adds a service.

**How production solves it:**
- HNSW indices with parameters `M=16, ef_construction=200, ef_search=64` for the canonical "fast + accurate enough" preset.
- Or hybrid: bit-quantized flat for the first-stage filter, float32 rescore on top-k (this is the R4 escape hatch).
- Or a fully managed vector DB (Pinecone, Weaviate Cloud) when the operational story matters more than the cost.

**Resources:**
- `SURVEY-rag-embedding-index.md` §Axis B for the migration trigger and option comparison.
- [HNSW paper (Malkov & Yashunin, 2018)](https://arxiv.org/abs/1603.09320).
- [Qdrant binary quantization deep dive](https://qdrant.tech/articles/binary-quantization/).

**Decision recorded:** Default `naive-first` — sqlite-vec flat KNN in R0-R4. The R4 bit-quantization toggle is the bridge; HNSW migration is v2 territory.
</details>

<details>
<summary><strong>Anthropic native Citations API (A3)</strong> — after Milestone R2 · <code>naive-first</code></summary>

**After milestone:** R2 — RAG core + Explain affordance
**Strategy:** `naive-first` *(default — A1 structured JSON is provider-agnostic; A3 is a Claude-only opportunistic optimization for v1.5)*.

**Naive approach:** A1 — prompt the model to emit `{answer, citations: [{chunk_id, paper_id, page, quote}]}`. Validate `chunk_id` membership server-side. Works on both OpenAI and Anthropic.
**Production approach:** When `provider=anthropic`, swap to A3 — pass retrieved chunks as `type: "document"` content blocks with `citations: {"enabled": true}`. Claude returns citation spans natively, with byte-offsets into the source text.
**Why it matters:** A3 eliminates semantic hallucination (the cited chunk actually contains the claim, because Claude is grounding to the exact span it cited). A1's set-membership validation catches only `chunk_id` hallucination, not "wrong-passage" hallucination.

**The gap:**
- A1 can't catch a semantically wrong citation (cited chunk is valid, but doesn't support the claim).
- A3 is Claude-only; OpenAI still needs A1.
- A3 is incompatible with structured-output mode in the same call (you can't ask for `{answer, citations: ...}` AND get native citations).

**How production solves it:**
- Dual-path: A1 universally, A3 opportunistically when `provider=anthropic` AND a user reports a hallucinated citation.
- Or: ship A1 + an offline `eval` that runs A3 on a sample of A1 outputs and reports the disagreement rate as a quality metric.

**Resources:**
- `SURVEY-rag-citations.md` §Axis A3 and §Axis E for the full A1-vs-A3 trade-off.
- [Anthropic Citations docs](https://platform.claude.com/docs/en/build-with-claude/citations).

**Decision recorded:** Default `naive-first` — A1 in R2 universally. A3 is a v1.5 opportunistic upgrade when the first user-reported hallucinated citation lands.
</details>

<details>
<summary><strong>Voyage-3.5 multilingual embeddings</strong> — after Milestone R1 · <code>naive-first</code></summary>

**After milestone:** R1 — Ingestion + Library page
**Strategy:** `naive-first` *(default — `text-embedding-3-small` is fine for English-only v1)*.

**Naive approach:** `openai.text-embedding-3-small` at 1536 dims. Strong on English, mediocre on cross-lingual queries.
**Production approach:** Voyage-3.5 (or Cohere multilingual-v3) at 1024 dims. Strong on 100+ languages including the academic-paper-heavy ones (Mandarin, German, French).
**Why it matters:** The moment Zotero ships in v1.5, the library will include non-English papers. `text-embedding-3-small` returns mediocre retrieval for cross-lingual queries (e.g., English question, German paper).

**The gap:**
- `text-embedding-3-small` is English-strong and cross-lingual-mediocre (MIRACL benchmark).
- Voyage-3.5 is competitive on English and substantially better on cross-lingual.
- Migration is a clean re-embed — no architecture change, just an `EMBEDDING_CONFIG` swap and a backfill job.

**How production solves it:**
- `EMBEDDING_CONFIG["voyage"]` stanza, already stubbed in `RAG-DECISIONS.md` §4.
- Backfill job reads `chunks` where `embedding_model_version != current_model`, re-embeds, updates the row.
- Cutover is per-user (so power users with non-English libraries swap first).

**Resources:**
- `SURVEY-rag-embedding-index.md` §Axis D for the cross-lingual analysis.
- [Voyage-3.5 announcement](https://blog.voyageai.com/2024/06/03/voyage-large-2/) (or whichever is current).
- [MIRACL multilingual retrieval benchmark](https://project-miracl.github.io/).

**Decision recorded:** Default `naive-first` — `text-embedding-3-small` in v1. Voyage-3.5 swap is the v1.5 forcing function when Zotero brings non-English papers.
</details>

<details>
<summary><strong>Hybrid retrieval (BM25 + dense)</strong> — after Milestone R2 · <code>naive-first</code></summary>

**After milestone:** R2 — RAG core + Explain affordance
**Strategy:** `naive-first` *(default — dense-only is fine for v1; hybrid is a precision lift when relevance complaints land)*.

**Naive approach:** Pure dense retrieval — embed query, KNN against chunk embeddings, top-k.
**Production approach:** Hybrid — BM25 lexical score + dense similarity, fused via reciprocal-rank-fusion (RRF) or weighted sum. Catches exact-keyword matches (author names, technical terms) that dense embeddings sometimes smooth over.
**Why it matters:** Dense retrieval can miss queries like "what does Vaswani say about positional encoding" if "Vaswani" isn't strongly weighted in the embedding. BM25 catches the exact-author case trivially.

**The gap:**
- Dense-only misses exact-keyword matches (author names, acronyms, very specific technical terms).
- BM25-only misses semantic-similarity matches (paraphrased queries).
- Hybrid is a 10-20% recall lift on academic-retrieval benchmarks at the cost of one more index.

**How production solves it:**
- sqlite-vec doesn't ship BM25; pair it with sqlite's FTS5 virtual table (built-in).
- Fuse with RRF: `score = 1/(k + rank_dense) + 1/(k + rank_bm25)`.
- Or use a service like Qdrant (hybrid search built-in) when the operational story matters more.

**Resources:**
- `SURVEY-rag-embedding-index.md` §Axis E (if extended) for the hybrid analysis.
- [Reciprocal rank fusion paper (Cormack et al., 2009)](https://plg.uwaterloo.ca/~gvcormac/cormacksigir09-rrf.pdf).
- [sqlite FTS5 docs](https://www.sqlite.org/fts5.html).

**Decision recorded:** Default `naive-first` — dense-only in R2. Hybrid is v1.5+ when a user reports "I searched for an author name and got nothing useful."
</details>

## Milestones

### Milestone R0: Pre-work — streaming variant + schema substrate

- **Goal:** Lay every foundation that doesn't make sense to bundle into a feature milestone. Ship nothing user-facing; ship everything the next four milestones depend on.
- **Delivers:**
  - `LLMInterface.stream_generate_completion(prompt, system_prompt, **kwargs) -> AsyncIterator[str]` for both Anthropic and OpenAI SDKs, using their native streaming APIs (not chunking the final response).
  - Docstring on the new method codifying the retry contract: pre-stream errors are retried via `_RETRY_LLM`; mid-stream errors are NOT retried; mid-stream Anthropic errors are classified via `exc.body['error']['type']` (SDK bug: status is 200).
  - `EMBEDDING_CONFIG` in `config/settings.py` **parallel to** `LLM_CONFIG` (do not extend `LLM_CONFIG`). Default `openai.text-embedding-3-small` at full **1536 dims** (do not truncate to 512 — the prior `SURVEY.md`'s 512-truncation was for card-dedupe, not RAG-query). Stubbed `voyage` stanza commented out for v1.5.
  - `EMBEDDING_REQUEST_TIMEOUT_SECONDS` and `EMBEDDING_CONNECT_TIMEOUT_SECONDS` env-driven in settings (mirroring M3's `LLM_REQUEST_TIMEOUT_SECONDS` pattern).
  - `USE_BIT_QUANTIZATION` env flag (default `false`) — surfaced now so R4 doesn't have to add config.
  - `sqlite-vec` Python package added to `pyproject.toml`; SQLite extension loaded in `backend/db/database.py` engine creation. Platform-conditional (extension binary differs Linux/macOS/Windows; `sqlite_vec.loadable_path()` resolves it).
  - Schema migration in `backend/db/database.py` (idempotent `CREATE TABLE IF NOT EXISTS`): `papers`, `chunks`, `chunk_embeddings` (virtual table via `vec0`). Verbatim from `RAG-DECISIONS.md` §3, including `user_id INTEGER NOT NULL DEFAULT 1` on every new row-table and `papers.source_session_id INTEGER REFERENCES sessions(id) ON DELETE SET NULL`.
  - `tests/conftest.py` extended with three new fixtures: `sqlite_vec_engine` (session-scoped engine with extension loaded), `mock_embedding_response` (patches embedding endpoint with deterministic vectors), `mock_anthropic_stream` (async generator yielding token chunks for streaming tests).
  - One-shot benchmark script `scripts/bench_sqlite_vec.py` that times flat-KNN on 50K synthetic vectors on the user's hardware — confirms or invalidates the M1-Mac Garcia 2024 number before R2 commits the latency budget.
  - One-shot bit-quantization recall calibration script `scripts/bench_bit_quantization.py` (30-50 hand-labeled query/chunk pairs from a sample corpus — reports recall@10 to confirm Qdrant's 98.47% claim transfers to our domain).
- **Key challenges:**
  - Async generators in Python — `yield` from `async def` is a subtle distinction from regular coroutines (Equip item).
  - The Anthropic SDK's mid-stream-error-is-HTTP-200 bug requires classification logic that doesn't exist for non-streaming calls.
  - `sqlite-vec` platform-conditional loading — CI may run on a different OS than the dev machine; the test fixture has to be robust.
  - `papers.source_session_id` references `sessions` which already exists from M1-M7 — make sure the migration doesn't re-create the existing table or break `recover_stuck_sessions`.
- **Acceptance criteria:**
  - [ ] `LLMInterface.stream_generate_completion` exists with unit tests for: happy-path token stream (both providers), pre-stream error → `_RETRY_LLM` retries (both providers), mid-stream error → propagates to caller (both providers).
  - [ ] `EMBEDDING_CONFIG` is importable from `config.settings` and contains the openai stanza with 1536 dims; `pyproject.toml` includes `sqlite-vec` and `openai` (already there).
  - [ ] `sqlite-vec` extension loads in the test runner; one trivial flat-KNN test passes (insert 10 vectors, query top-3).
  - [ ] Schema migration applies cleanly to a fresh DB AND to an existing DB with sessions/cards from M1-M7 (idempotent — running it twice is a no-op).
  - [ ] `scripts/bench_sqlite_vec.py` runs end-to-end and reports a p95 query latency number on the user's hardware (records the number in a comment in `RAG-DECISIONS.md` if it diverges materially from the Garcia 2024 reference).
  - [ ] `ruff check` passes on all new/modified files.
  - [ ] Existing M1-M7 tests still pass (`uv run pytest`).
- **Enables:** R1 can write embeddings on ingest; R2 can do retrieval; R3 has a streaming method to wire over SSE; R4 has the bit-quantization toggle ready to flip.

### Milestone R1: Ingestion + Library page

- **Goal:** Users can upload a PDF or `.bib`, see all their papers, search/filter, re-read passages, and link a card-gen session to an existing paper.
- **Delivers:**
  - `POST /api/v1/papers` — accepts either `multipart/form-data` (file upload) or `application/json` (metadata-only). PDF path reuses `pdf_service` for text extraction + chunking. `.bib` path parses references and creates metadata-only papers (no chunks). JSON path stores metadata directly (no file).
  - Each ingested chunk gets an embedding via `EMBEDDING_CONFIG`. Synchronous embed-on-ingest, with `embedding_status='pending'` fallback for API failures + a cron-style backfill (cron itself is a v1.5 chore; for v1, a `POST /api/v1/papers/backfill-embeddings` admin route is enough).
  - `GET /api/v1/papers` — list with pagination (`page`, `per_page`), filter by `source` (upload/bib), search by `title`/`authors`, sort by `created_at`/`title`.
  - `GET /api/v1/papers/{id}` — paper detail with chunks summary (count, total tokens, embedding status breakdown).
  - `DELETE /api/v1/papers/{id}` — 204 on success; cascades to chunks and chunk_embeddings (per the schema's `ON DELETE CASCADE`).
  - `GET /api/v1/papers/{id}/chunks` — chunks list with page refs.
  - Frontend Library page at `/library` (`frontend/src/pages/LibraryPage.tsx`). Lists papers in a table/grid. Supports search input, source filter dropdown, sort dropdown. "Upload" button opens an upload dialog (re-uses existing PDF dropzone pattern from `UploadPage`).
  - `PaperDetailPage` at `/library/:paper_id` if R1 scope allows; otherwise deferred to R3. `/phased-plan-auto` makes the call.
  - Sessions↔Papers bridge: on the existing card-gen upload screen, a "Use existing paper" toggle adds a dropdown of papers (from `GET /api/v1/papers`). Picking one wires the session to the paper via `papers.source_session_id` post-creation. "Upload new" path remains the default (existing behavior).
  - Test fixtures extended: `tmp_paper` (creates a Paper + chunks + embeddings in tmp_path), `tmp_chunks` (just chunks, no full Paper). Routes get happy-path + error-path tests using `TestClient` with dependency overrides.
  - Frontend tests using `renderWithProviders` from M6: at least one LibraryPage component test (renders + search input + filter dropdown + paper row).
- **Key challenges:**
  - Embedding cost UX — a 50-page paper is ~100 chunks = ~30s of synchronous embedding API time. Use OpenAI's batch endpoint (up to 2048 inputs per call) to collapse this to ~1s.
  - `.bib` parsing — `bibtexparser` (Python lib) handles the common cases; edge cases (concat strings, non-BibTeX `.bib` variants) are out of scope.
  - The Sessions↔Papers bridge is asymmetric (only Papers point to Sessions) — make sure the upload-screen dropdown correctly POSTs the chosen `paper_id` to the existing session-create route, which sets `papers.source_session_id` after the session is created (or via a follow-up PATCH).
  - Frontend `LibraryPage` is the first new route since M7 — confirm the existing route-element pattern accommodates it without prematurely migrating to `createBrowserRouter`.
- **Acceptance criteria:**
  - [ ] Upload a 50-page PDF via `/library` → appears in the list within 30s with `chunks_count > 0` and `embedding_status` mostly `ready` (some `pending` is acceptable if rate-limited).
  - [ ] Upload a `.bib` file → metadata-only papers appear in the list with `chunks_count = 0`.
  - [ ] `GET /api/v1/papers?search=transformer` returns papers matching title/author (`search` is `LIKE %query%` for v1).
  - [ ] `DELETE /api/v1/papers/{id}` returns 204 and a subsequent `GET` returns 404; `chunks` and `chunk_embeddings` rows are gone.
  - [ ] Existing card-gen sessions (M1-M7 path) continue to work without specifying a Paper — `papers.source_session_id` stays NULL for legacy sessions.
  - [ ] New card-gen sessions can pick an existing Paper from the dropdown; `papers.source_session_id` is populated.
  - [ ] ≥ 80% line coverage on new backend code (`backend/services/paper_service.py`, `backend/api/v1/papers.py`).
  - [ ] At least one `LibraryPage` frontend test and one `papers.ts` API client test.
  - [ ] All M1-M7 tests still pass.
- **Enables:** R2 has a corpus to retrieve from; R3 has a route to point Ask Library against; R4 has a corpus to demo Find-related-papers on.

### Milestone R2: RAG core endpoint + Explain affordance (non-streaming)

- **Goal:** `POST /api/v1/rag/query` works end-to-end; per-card "Explain" surfaces a non-streaming answer with validated citations.
- **Delivers:**
  - `POST /api/v1/rag/query` body: `{query: str, paper_id: Optional[int], top_k: Optional[int]}`. Defaults: `paper_id=None` (cross-library), `top_k=3` if `paper_id` else `top_k=8`. Returns `{answer: str, citations: [{chunk_id, paper_id, page, quote}, ...]}` as plain JSON (non-streaming — streaming arrives in R3).
  - Retrieval implementation: embed `query` via `EMBEDDING_CONFIG`, KNN search via `sqlite-vec` flat index. Apply `user_id` and (optional) `paper_id` filters at SQL level (not post-hoc). Top-k results join back to `chunks` for text + page refs.
  - Generation implementation: citation-first prompt template (drafted in this milestone, version-pinned in `prompts/rag_v1.md` or similar). Prompt presents retrieved chunks tagged with their `chunk_id` and instructs the LLM to only cite IDs it actually used. Output via OpenAI `response_format: json_schema, strict: true` for OpenAI; via prompted JSON + post-parse for Anthropic.
  - Server post-validates every `citation.chunk_id` is in the retrieved set. **Fail-fast on miss** — return HTTP 502 "upstream LLM returned hallucinated citation; please regenerate." (Semantic similarity check between claim sentence and cited chunk is v1.5+.)
  - Citation chips component on the ReviewPage: below each card, an "Explain" expansion. Click to call `/rag/query` with `paper_id` = card's source paper. Render answer + inline citation chips. Click a chip → expandable passage view in a side-panel (shows the chunk text + page ref + paper title).
  - Golden retrieval fixture in `tests/rag/fixtures/golden_corpus.json` — 10 chunks across 3 papers with 15-20 hand-labeled `(query, expected_chunk_id)` pairs. `tests/rag/test_retrieval_golden.py` measures recall@3 and asserts it's ≥ 70% (calibrate target during impl if 70% is the wrong bar).
  - Frontend test: `ReviewPage` test covering the Explain expansion (mocked `/rag/query` response, asserts the citation chip rendered, clicking chip opens passage view).
- **Key challenges:**
  - The citation-first prompt template is novel — expect 2-3 iterations during impl to get the LLM to reliably emit valid JSON with valid `chunk_id`s. Anthropic via prompted JSON is fussier than OpenAI's `response_format`.
  - The validation step has to be in a service-layer function (not the route) so it's testable in isolation. Pure function: `validate_citations(response: dict, retrieved_ids: set[int]) -> bool`.
  - Latency budget — 5s for 200 words means: retrieval ~50ms + prompt-build ~10ms + LLM call ~4s + validation + serialize ~10ms. The LLM call is the dominant cost; budget headroom is in retrieval. Confirm R0's bench supports this.
  - Citation chip click → passage side-panel is a new pattern — share with R3's Ask Library page (R3 reuses `CitationContent` for the side-panel body).
  - The fail-fast on hallucinated `chunk_id` means a Regenerate UX is needed in R2 (not R3) — first version is just "click Explain again."
- **Acceptance criteria:**
  - [ ] Click Explain on a card from a paper with embeddings → response in ≤ 5s end-to-end (manual timing on a 200-word answer).
  - [ ] Retrieval recall@3 ≥ 70% on the golden fixture.
  - [ ] `validate_citations` rejects any response with a `chunk_id` not in the retrieved set (unit test).
  - [ ] Citation chips render below the answer; clicking one opens a side-panel showing the chunk's full text + page ref + paper title.
  - [ ] If the LLM returns a hallucinated `chunk_id`, the API returns 502 and the frontend shows a "Try again" affordance (not a crash).
  - [ ] ≥ 80% line coverage on new backend code (`backend/services/rag_service.py`, `backend/api/v1/rag.py`).
  - [ ] At least one ReviewPage frontend test covering Explain.
  - [ ] M1-M7 + R0 + R1 tests still pass.
- **Enables:** R3 has a non-streaming endpoint to retrofit with streaming; the citation-rendering component is built and ready to specialize for Ask Library footnotes; Find-related-papers (R4) reuses the retrieval path.

### Milestone R3: Ask Library page + streaming + UX polish

- **Goal:** F2 (Ask Library) page works end-to-end; F1's Explain is now streaming with ≤ 2.5s p95 TTFT; both have a Regenerate affordance.
- **Delivers:**
  - `POST /api/v1/rag/query/stream` body: same as `/rag/query`. Returns `EventSourceResponse` (SSE). Event sequence: zero or more `event: message` events carrying token chunks of the `answer` field; one final `event: citations` event carrying the JSON `citations` array; one `event: done` event. Mid-stream errors surface as `event: error` and close the connection.
  - Server-side streaming is implemented via `fastapi.sse.EventSourceResponse` (FastAPI 0.135+, falls back to `sse-starlette` if upgrade is blocked).
  - Frontend uses `@microsoft/fetch-event-source` for the streaming consumer (supports POST + custom headers; native `EventSource` cannot). Keeps TanStack Query for non-streaming siblings (`/papers`, `/cards`).
  - Both endpoints (`/rag/query` non-streaming from R2 AND `/rag/query/stream` new in R3) remain available — same request body, different response shape. Frontend chooses based on UX requirements (Explain uses streaming; Find-related-papers in R4 uses non-streaming).
  - Frontend Ask Library page at `/ask` (`frontend/src/pages/AskLibraryPage.tsx`). Search input at top; on submit, calls `/rag/query/stream` with no `paper_id`. Streams the synthesis answer at top; finalizes per-paper grouped footnote-style citations at the bottom (citations grouped by `paper_id` server-side).
  - Regenerate affordance on the Explain panel (R2's surface) AND on the Ask Library page — re-issues the request with the same body. Uses `AbortController` to cancel any in-flight stream first.
  - Streaming graceful degradation: if `EventSourceResponse` connection fails before any tokens arrive, frontend falls back to a single non-streaming call to `/rag/query` with the same body. Logged client-side for observability.
  - `PaperDetailPage` at `/library/:paper_id` ships here if R1 deferred it.
  - One added `learning-docs/` entry — "Streaming + retry interaction patterns: why pre-stream-retry-only is the only sane composition."
  - Smoke test in Safari/iOS for the SSE consumer (per `RAG-DECISIONS.md` §9.3 open question).
- **Key challenges:**
  - The dual `answer`-stream + `citations`-finalize design splits responsibilities — the streaming endpoint has to maintain its own state machine (collecting tokens AND collecting the JSON-parseable end-of-response). The simplest implementation reads the LLM stream into a buffer, emits text deltas as `event: message`, then parses the final JSON for `citations` and emits `event: citations`.
  - Anthropic mid-stream errors (HTTP 200 + body type='error') vs. OpenAI mid-stream errors (typically chunk with `finish_reason='error'`) — different classification paths, both need to map to `event: error`.
  - Streaming graceful degradation logic — the frontend can't always tell whether a connection failed pre-stream or mid-stream. Heuristic: if zero `event: message` events were received before disconnect, fall back; if at least one was received, surface "incomplete" + Regenerate.
  - The Ask Library page is the first page that consumes streaming + does cross-paper rendering — the citation footnotes have to group by `paper_id` AND link back to the per-paper detail page.
  - Make sure the streaming endpoint doesn't break non-streaming (`/rag/query` from R2 continues to work and use the same prompt template).
- **Acceptance criteria:**
  - [ ] TTFT on F1 Explain ≤ 2.5s p95 across a benchmark of 10 cards on a paper of ~50 pages (timed via the streaming endpoint).
  - [ ] Full response on Explain ≤ 5s for a 200-word answer.
  - [ ] Ask Library returns synthesis + grouped citations within 5s for a 200-word answer.
  - [ ] Streaming gracefully degrades to non-streaming when the SSE connection fails (manual test: kill the connection before the first `event: message`, observe fallback).
  - [ ] Regenerate button on Explain AND Ask Library cancels in-flight requests and re-issues.
  - [ ] Citation footnotes on Ask Library group by `paper_id`; clicking a footnote links to `/library/:paper_id` (if PaperDetailPage shipped) or opens the side-panel passage view (if not).
  - [ ] Smoke test passes on Safari/iOS — at least the basic streaming round-trip works (not necessarily perfect — note any quirks).
  - [ ] ≥ 80% line coverage on new backend code (`backend/api/v1/rag.py` streaming route).
  - [ ] At least one AskLibraryPage frontend test (mocked SSE response).
  - [ ] One `learning-docs/` entry exists describing the retry-stream composition rationale.
  - [ ] M1-M7 + R0 + R1 + R2 tests still pass.
- **Enables:** R4 can add the lightweight Find-related-papers button using the existing non-streaming endpoint and citation-rendering components; UX is now feature-complete for the V1 headline flows.

### Milestone R4: Hardening + Find-related-papers button

- **Goal:** Ship the lightweight version of Flow 3 (replaced concept-extraction with a single retrieval per card), plus the hardening items the critiques flagged. After this, RAG v1 is feature-complete and the codebase is in a state worth merging to `main`.
- **Delivers:**
  - `POST /api/v1/papers/related` body: `{query: str, top_k: Optional[int]}`. Default `top_k=3`. Returns top-3 papers ordered by best-chunk distance (deduplicated from chunk-level results — first result per `paper_id` wins). Shape: `[{paper_id, title, authors, year, best_chunk: {chunk_id, page, text_snippet}, score}, ...]`.
  - Frontend: per-card "Find related papers" button on ReviewPage. Calls `/papers/related` with `query = card.front + "\n" + card.back`. Renders top-3 papers in a compact card-list under the source card. Each related-paper card links to `/library/:paper_id`.
  - `EMBEDDING_CONFIG`'s connect/request timeouts wired from settings (R0 landed the config; R4 wires them into the actual embedding client calls — mirroring M3's `LLM_REQUEST_TIMEOUT_SECONDS` pattern).
  - Bit-quantization toggle in `EMBEDDING_CONFIG` (off by default) — R0 surfaced the flag; R4 implements the `vec0_bit` companion table + 3× rescore path behind the flag. Run R0's `scripts/bench_bit_quantization.py` to confirm recall@10 ≥ 95% on the user's corpus before flipping. Stays OFF in v1 production.
  - Final encoded-URL audit pass on the new RAG endpoints (per M2 cycle-1 finding #14 carry-over). All `paper_id`, `chunk_id` path/query params are integer-typed in FastAPI; verify no string interpolation is escaping URLs incorrectly.
  - Latency budget revalidation: re-run R3's TTFT benchmark on a corpus that's grown by ~5x since R2 (more papers ingested during R3 development) — confirm budget still holds. If not, document the regression and either flip bit-quantization or note the trigger threshold for v2 HNSW migration.
  - `learning-docs/` closeout entry covering the full RAG v1 design (one-page summary + lessons learned vs. critiques).
  - Notion journal entry summarizing R0-R4 outcomes vs. the locked decisions in `RAG-DECISIONS.md`.
  - Update `ROADMAP-RAG.md` Status table to reflect completion.
- **Key challenges:**
  - Dedup at the SQL level (one row per `paper_id` from a multi-row chunk query) — likely `GROUP BY paper_id ORDER BY MIN(distance)` or a window-function trick.
  - The Find-related-papers button surfaces an interaction the user hasn't seen before — pre-test the copy ("Find related papers" vs. "Related papers" vs. "More like this") with a quick UX check before committing.
  - Bit-quantization rescore is a non-trivial query rewrite — the `vec0_bit` table query is a coarse top-3k, then a fine top-k against the float32 `chunk_embeddings`. Test that the recall on the golden fixture stays ≥ 95% of the float32 baseline.
  - The corpus-growth latency revalidation may surface that R2's recall@3 threshold (70%) was too lenient — if so, document it and either tighten the threshold for v1.5 or note the gap.
- **Acceptance criteria:**
  - [ ] Click "Find related papers" on a card → top-3 papers display within 2s.
  - [ ] Each related-paper result has `paper_id`, title, authors, year, a single best chunk snippet (truncated), and links to `/library/:paper_id`.
  - [ ] `EMBEDDING_CONFIG` timeouts are honored — manual test: set `EMBEDDING_REQUEST_TIMEOUT_SECONDS=0.001`, confirm the embedding call fails fast with a clean error.
  - [ ] Bit-quantization toggle: when `USE_BIT_QUANTIZATION=true`, the query path hits `vec0_bit` first and rescores; recall@10 on the golden fixture stays ≥ 95% of the float32 baseline.
  - [ ] No string-interpolation URL bugs in any new endpoint (audit pass documented).
  - [ ] Final TTFT benchmark passes on a corpus ≥ 5x R2's size; if not, regression is documented + thresholds for v2 HNSW migration recorded in `RAG-DECISIONS.md`.
  - [ ] ≥ 80% line coverage on new backend code (`backend/api/v1/papers.py` related-papers route, bit-quantization path).
  - [ ] At least one frontend test for the Find-related-papers button.
  - [ ] `learning-docs/` closeout entry exists.
  - [ ] M1-M7 + R0-R3 tests all still pass.
- **Enables:** RAG v1 ships. `main` branch is ready for merge. v1.5 work (Zotero, concept extraction, native Anthropic citations, Voyage multilingual) starts from a hardened base.

## Status

| Milestone | Status | Notes |
|-----------|--------|-------|
| R0. Pre-work: streaming variant + schema substrate | Not started | Substrate-only; ships nothing user-facing. Foundation gate cleared. |
| R1. Ingestion + Library page | Not started | Depends on R0's schema + `EMBEDDING_CONFIG` + `sqlite-vec` extension. |
| R2. RAG core endpoint + Explain affordance (non-streaming) | Not started | Depends on R1's corpus; introduces citation-first JSON + golden fixture. |
| R3. Ask Library page + streaming + UX polish | Not started | Depends on R2's prompt template + R0's streaming method; adds SSE + Ask page. |
| R4. Hardening + Find-related-papers button | Not started | Depends on R3's UX patterns + R2's retrieval path; v1 closeout milestone. |

## Revision Log

- 2026-05-11 — Initial roadmap created from `RAG-DECISIONS.md` (locked 2026-05-11), which consolidates `BRAINSTORM-V2.md` + three RAG surveys (`SURVEY-rag-streaming.md`, `SURVEY-rag-embedding-index.md`, `SURVEY-rag-citations.md`). Five milestones (R0-R4) pre-named in `RAG-DECISIONS.md` §1 and §5. Foundation gate items pre-identified in `RAG-DECISIONS.md` §10 and auto-checked under autonomous mode per user direction. Endpoint inventory used verbatim from `RAG-DECISIONS.md` §5; schema used verbatim from §3.
