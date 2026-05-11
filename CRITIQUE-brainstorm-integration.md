# Critique: BRAINSTORM.md — Integration-with-existing-code lens

**Summary.** This brainstorm does **not** integrate cleanly. Three pieces of existing scaffolding (chunking in `PDFProcessor.segment_content` + `chunk_markdown`, the `Session.source_file`/paper duality, and the non-streaming `LLMInterface`) all need pre-work before RAG can land, and the brainstorm under-specifies all three. A separate "M0 / pre-work" milestone is required, or the new Knowledge Service will silently duplicate ~200 lines of chunking logic and the streaming RAG path will collide with the `_RETRY_LLM` decorator.

---

## Findings (ranked by severity)

### CRITICAL-1 — The Knowledge Service silently re-implements chunking that already exists in two places

**Severity:** Critical
**Evidence:**
- `BRAINSTORM.md:105` — Knowledge Service responsibilities: "- chunking / - embedding / - retrieval / - RAG gen".
- `BRAINSTORM.md:140-150` — Axis 1 ("Chunking strategy") lists five options as if no chunking exists today.
- Existing chunking #1: `modules/pdf_processor.py:144-176` (`PDFProcessor.segment_content` — splits on paragraphs into `CHUNK_SIZE`-char chunks).
- Existing chunking #2: `backend/services/session_service.py:607-672` (`chunk_markdown` — splits on `##`/`#` headings into `CHUNK_SIZE`-char chunks with image-association tracking).
- Existing chunking #3: `backend/services/session_service.py:118+` (`create_page_batches` — page-based batching with 1-page overlap for native-PDF Anthropic).
- Brainstorm only acknowledges #3 ("Page-as-chunk for native-PDF Anthropic path (reuses what M2 already does).") and treats #1/#2 as if they don't exist.

**Reasoning.** Chunking for *generation* (12,000 chars to fit a context window with one shot per chunk) and chunking for *retrieval* (~512 tokens for embedding granularity) are genuinely different problems — but the brainstorm doesn't say so, and the natural reading is that the new "Knowledge Service" owns all chunking. If a contributor implements that as written, the codebase ends up with four chunking implementations with subtly different boundary rules, none of which is the canonical one. The right answer is either (a) extract a shared `Chunker` module that both generation and retrieval call with different `chunk_size` parameters, or (b) explicitly state that retrieval-chunking is a *parallel* path with no expectation of unification. Pick one before writing code.

**Recommended change.** Add a paragraph to Components that says: "Retrieval-chunking is a separate concern from generation-chunking. Generation chunks the full input to fit one LLM call; retrieval chunks at ~512 tokens for embedding granularity. We will not merge these initially; we will extract a `modules/text_chunker.py` module after RAG ships, once both consumers' boundary rules are observable." Then state explicitly which existing function (if any) the retrieval-chunker shares with.

---

### CRITICAL-2 — `Paper` collides semantically with `Session.source_file`; no migration story

**Severity:** Critical
**Evidence:**
- `BRAINSTORM.md:118-126` — proposed schema: `papers`, `chunks`, `chunk_embeddings`, `concepts`, `concept_chunks`, `concept_cards`, `zotero_sync_state`.
- `BRAINSTORM.md:221-222` — "the new 'paper library' is a separate table (Paper) from sessions — a session refers to a paper but lifecycle differs (sessions are short-lived; papers are long-lived)."
- Existing schema: `backend/db/models.py:55-85` — `Session.filename`, `Session.file_path`, `Session.source_type` (`pdf` | `markdown`), `Session.pdf_metadata` (JSON for selected pages/chapters).
- Existing FK behavior: `backend/db/models.py:82-84` — `cards` has `cascade="all, delete-orphan"` on `Session`. Today `DELETE session` cascades to all its cards.

**Reasoning.** The brainstorm asserts Paper and Session are "separate tables" but doesn't say what links them. Three concrete questions are unresolved:

1. **When a user uploads `attention.pdf`, do we create a `Session` row, a `Paper` row, or both?** If both, who creates the `Paper` row — the upload route, the generation background task, or a new "library" upload route? If only `Paper`, the existing `Session.file_path` becomes dead data for library uploads.
2. **What happens when the user `DELETE`s a session in `/api/v1/sessions/{id}` (existing route at `sessions.py`)?** Today that cascades to cards and removes the PDF from `data/.processing/uploads/`. If `Paper` now also references the file, deleting the session orphans the paper (or vice versa: deleting the paper orphans every session that ever referenced it).
3. **Migration of existing sessions.** Every session already in the DB has a `file_path` pointing at `data/.processing/uploads/`. Do we backfill `Paper` rows for them on first boot, or are they "legacy sessions with no Paper" — i.e. Explain doesn't work on them?

The brainstorm punts all three. If RAG ships without an answer, the first user complaint will be "I deleted the session and now the library is broken." A migration story must be in v1, not v1.5.

**Recommended change.** Pick one of two models and commit:
- **Model A (Paper owns the file):** rename `Session.file_path` to nullable; add `Session.paper_id` FK; the upload route creates `Paper` first, then `Session` referencing it; deleting a `Session` does **not** delete the `Paper`; deleting a `Paper` cascades-or-prevents based on whether any session references it. Backfill `Paper` rows for existing sessions in a startup migration.
- **Model B (Session and Paper are independent):** library-upload route creates `Paper` only; session-upload route creates `Session` with `file_path` as today; a Session may *optionally* be linked to a Paper via a nullable `paper_id`; Explain works only on sessions where `paper_id` is set. No backfill of old sessions; they remain Explain-less.

Model B is cheaper and additive; the brainstorm should commit to it explicitly.

---

### HIGH-1 — `LLMInterface` has no streaming variant; RAG explain requires one and the brainstorm hand-waves it

**Severity:** High
**Evidence:**
- `BRAINSTORM.md:220` — "Existing `LLMInterface` is reused for the RAG generation step. The `_RETRY_LLM` decorator and JSON helper apply unchanged. We may add a `stream_generate` variant for streaming RAG answers."
- Public API of `LLMInterface` (`modules/llm_interface.py`): `generate_completion` (returns `str`, line 246), `generate_structured_output` (returns `dict`, line 269), `generate_structured_from_pdf` (line 470), `generate_structured_from_markdown` (line 615). **All return concrete values, none yield.**
- `_RETRY_LLM` (`modules/llm_interface.py:53-68`) wraps SDK calls in `tenacity.retry` — by design a *function-completion* policy, not an event-stream policy.
- Brainstorm Flow 1 (`BRAINSTORM.md:28`): "streams a 200-word explanation back, with inline citations [p.3], [p.4]."

**Reasoning.** "May add a `stream_generate` variant" is the entire commitment. That sentence hides at least four design decisions: (a) what's the return type — `Iterator[str]`, `AsyncIterator[str]`, an SSE-shaped event dict? (b) how does `_RETRY_LLM` apply — abandon-and-restart on mid-stream failure (loses partial output but simple) or buffer-and-replay (preserves UX but complex)? (c) how is structured output composed with streaming — citations need post-parse validation but you can't parse mid-stream JSON; (d) how does the *retrieved-chunks* payload get into the prompt — as concatenated context (lossy provenance) or as a structured tool/document-block (provider-specific). The brainstorm doesn't address any of these, and the choices compound (e.g., choosing "tool-call" mode means the retry policy needs to also handle partial tool-call streams).

**Recommended change.** Spike a `stream_completion(prompt, system_prompt, *, on_chunk: Callable[[str], None]) -> str` API on `LLMInterface` *as M0 pre-work*, before the brainstorm's Axis 4 ("Generation pattern") survey runs. The spike must answer: streaming retry semantics, structured-citation format, retrieved-chunks injection shape. Without those answers the survey can't reason about latency.

---

### HIGH-2 — `LLM_CONFIG` extension for embeddings is incompatible with the post-M3 structure

**Severity:** High
**Evidence:**
- `BRAINSTORM.md:223` — "Existing `LLM_CONFIG` in `config/settings.py` extends to include embedding model defaults (M3's pattern)."
- Actual structure (`config/settings.py:70-81`):
  ```python
  LLM_CONFIG = {
      "openai":    {"model": ..., "temperature": 0, "max_tokens": 1000},
      "anthropic": {"model": ..., "temperature": 0, "max_tokens": 32768},
  }
  ```
- M3 invariant (from same file's comment, lines 56-68): "There must be no `params.get('model', '<some-literal>')` fallbacks in `modules/llm_interface.py` — the only place a model name may appear as a literal is here." The dict is **keyed by chat-provider** and the model field is **the chat model name**.

**Reasoning.** Embedding models don't fit this shape. OpenAI has one provider name (`openai`) but two model families (`gpt-4` for chat, `text-embedding-3-small` for embeddings). Anthropic has no embeddings at all — the brainstorm's natural-reading of "Voyage as Anthropic's embedding partner" introduces a *third* provider that doesn't appear in `LLM_CONFIG` today. Trying to extend `LLM_CONFIG["openai"]["embedding_model"]` muddles two orthogonal concerns and leaves Anthropic with a dangling key. The right shape is a parallel `EMBEDDING_CONFIG` dict keyed by *embedding provider* (`openai`, `voyage`), with its own model + dim + truncation defaults.

**Recommended change.** Brainstorm should state explicitly: "We add `EMBEDDING_CONFIG` as a parallel top-level dict in `config/settings.py`, not extend `LLM_CONFIG`. Keys are embedding-provider names (independent from chat-provider names). The choice between `openai` chat + `voyage` embeddings is supported by design."

---

### HIGH-3 — Streaming + TanStack Query is non-trivial and the brainstorm punts on it

**Severity:** High
**Evidence:**
- `BRAINSTORM.md:224` — "Existing frontend stack (React 19 + TanStack Query + react-router) just adds two new pages (Library, AskLibrary) and one new component on ReviewPage (the Explain panel)."
- `BRAINSTORM.md:238` — open question #3: "Streaming UX — Server-Sent Events vs. WebSocket vs. polling for streaming the LLM answer to the frontend?"
- Existing pattern (`frontend/src/pages/ReviewPage.tsx:43-53`, `155-164`): every data-fetch is `useQuery` (status polling at 2000ms or 30s, never streaming).
- TanStack Query does not natively support `ReadableStream` responses — `useQuery`'s `queryFn` returns a `Promise<T>`, not an async iterator.

**Reasoning.** The brainstorm says "just adds two new pages" — but the Explain panel and AskLibrary page introduce a *new paradigm* (streaming responses) that's never appeared in this frontend. The current TanStack Query setup (`App.tsx:10` — bare `new QueryClient()`) doesn't even have global error handling, much less streaming support. Two design choices need to be made before any UI work starts: (a) **transport** — SSE via `EventSource` is the simplest, but `fetch` + `ReadableStream` allows POST bodies (important because retrieved-chunk requests carry the card_id and retrieval params); (b) **state shape** — `useState` for the accumulating text + a separate `useMutation` for kickoff is one pattern, a custom `useStreamingMutation` hook is another. Punting this to "open question #3" means the survey runs without knowing whether the answer changes the schema (e.g., whether `chunk_id` retrieval results are returned eagerly before the stream starts, or interleaved into the stream).

**Recommended change.** Before survey runs, decide: `fetch` + `ReadableStream` + `useState`-backed manual hook, OR adopt a small dep (TanStack Query v5+ `streamedQuery` helper exists but is fetch-flavored, not SSE). Document the trade-off explicitly. Also commit to either "retrieved chunks returned before stream starts, separate JSON response" or "retrieved chunks interleaved as the first stream event" — these have different state-shape consequences and are easy to bikeshed late.

---

### HIGH-4 — Router migration is implicit; the brainstorm doesn't decide it

**Severity:** High
**Evidence:**
- Current `App.tsx` (`frontend/src/App.tsx:31-66`): nested `<Routes>` with per-route `ErrorBoundary` wrapping. 4 routes. The post-M7 split version, ~78 lines, uses the *route-element* pattern (`element={<ErrorBoundary><HomePage /></ErrorBoundary>}`), not data-routers.
- Open finding (`CRITIQUE-m6.md` / referenced in `NEXT-STEPS.md` A2.6): `new QueryClient()` has no `staleTime`/`gcTime`/global `onError` configured — defaults cause aggressive refetch.
- Brainstorm proposes adding two new pages (`LibraryPage`, `AskLibraryPage`) plus a Settings page for Zotero connection (`BRAINSTORM.md:64`). That's 3 new top-level routes for a 4-route router.

**Reasoning.** Going from 4 routes to 7, with one of those routes needing data-loading (LibraryPage pagination + filter state) and another needing streaming (AskLibraryPage), is the inflection point at which `createBrowserRouter` + `loader` / `action` patterns start to pay for themselves. The brainstorm doesn't decide whether to migrate; if it ships with `<Routes>` and `useEffect`-driven loads on each page, the resulting code will look anachronistic against the data-router conventions. Conversely, migrating to `createBrowserRouter` mid-RAG-feature is its own milestone-sized chore that shouldn't be hidden inside "adds two new pages."

**Recommended change.** Brainstorm should state: "Router migration to `createBrowserRouter` is out of scope for v1. Library and AskLibrary will use the same `<Route element={...}>` pattern as existing pages. The migration is tracked as a separate pre-work item under NEXT-STEPS A2.6." Or, alternatively: "Router migration is M0 pre-work because we need `loader` for the paginated library." Pick.

---

### MEDIUM-1 — Test-fixture extension is unplanned and parallel infrastructure is the easy mistake

**Severity:** Medium
**Evidence:**
- Existing `tests/conftest.py:1-365` already provides `db_session`, `client`, `mock_anthropic_client`, `mock_openai_client`, `tmp_pdf`, `make_session`, `make_card`, `seed_active_prompt`, `patch_session_local`, `set_test_api_keys`, `no_real_sleep`.
- Brainstorm makes no mention of test infrastructure (`BRAINSTORM.md` has no "Testing" section).
- RAG-specific testing surface: embedding-API mocking, retrieval-result mocking, streaming-response mocking, vector-table fixtures, Paper/Chunk row factories.

**Reasoning.** Without an explicit fixture-extension plan, the natural path is for the new RAG tests to live in their own `tests/rag/conftest.py` with its own mocks. That creates two SDK-mocking conventions in the same suite (the existing `mock_anthropic_client` and a new `mock_openai_embeddings`). The existing conftest already documents the "patch where used, not where defined" rule (lines 18-23) — RAG tests must follow it. The right extension is:

- `mock_openai_embeddings_client` — sibling fixture to `mock_openai_client`, returns a MagicMock shaped to satisfy `response.data[0].embedding` (the OpenAI embeddings response form).
- `mock_voyage_client` — if Voyage gets adopted, third sibling.
- `make_paper`, `make_chunk`, `make_chunk_embedding` — sibling factories to `make_session` / `make_card`.
- `seed_library` — fixture that inserts N papers each with M chunks and pre-computed embeddings; needed for any retrieval-result assertion.
- `mock_retrieval_result` — pure-data fixture returning a list of `(chunk, score)` pairs; lets retrieval-consumer tests bypass the embedding-and-search round-trip.
- `tmp_chunks` — fixture of pre-tokenized text in `~512`-token windows for chunker tests, parallel to `tmp_pdf`.
- `mock_anthropic_stream` — wraps `client.messages.stream` (different SDK shape from `messages.create`); essential for the streaming `LLMInterface` variant.
- `no_real_sleep` already covers tenacity retries on streaming if streaming is implemented as retried-on-failure; if buffer-and-replay is chosen, a new fixture for replay state may be needed.

**Recommended change.** Add a "Testing" section to the brainstorm enumerating the above. Explicitly state that all new RAG fixtures live in the single `tests/conftest.py`, not in a parallel `tests/rag/conftest.py`.

---

### MEDIUM-2 — `tenacity` retry on streaming is undefined; this is a latent reliability bug

**Severity:** Medium
**Evidence:**
- `modules/llm_interface.py:53-68` — `_RETRY_LLM` is `retry(stop_after_attempt(5), wait_exponential_jitter(...))` applied to `_call_openai` and `_call_anthropic`. The semantics: invoke, observe full return, retry if exception is one of the typed transient errors.
- Anthropic SDK streaming returns an `MessageStream` object whose `.text_stream` is an *iterator*; the SDK call itself returns nearly immediately, then errors during iteration.
- Brainstorm Flow 1 (`BRAINSTORM.md:28`): "streams a 200-word explanation back."

**Reasoning.** `_RETRY_LLM` cannot wrap a streaming call as written — the retry-on-exception trigger fires only on the call site, not on iteration errors. Three resolution strategies, none of which the brainstorm picks:

1. **Abandon-and-restart.** If iteration raises, drop everything received so far and restart from the beginning. Simplest, but the user sees stuttering.
2. **Buffer-and-replay.** Wrap the stream in a class that buffers tokens; on iteration failure, re-call from scratch and skip past the buffered prefix before re-emitting. Complex but smooth UX.
3. **No retry on streaming.** Document explicitly that streaming RAG calls fail-fast and the UI handles retry as a user action.

Option 3 is the right v1 answer (small blast radius, clear contract). The brainstorm doesn't say.

**Recommended change.** Brainstorm should commit to option 3 for v1: "Streaming RAG calls do not retry. On error the partial response is discarded and the user clicks Retry. `_RETRY_LLM` is not applied to the streaming variant." Note this also bounds the streaming variant's failure-mode surface area — a deliberate trade.

---

### MEDIUM-3 — `sqlite-vec` install is not just `pip install`; Docker and CI need adjustments

**Severity:** Medium
**Evidence:**
- `BRAINSTORM.md:134` — "vector column via `sqlite-vec` extension, per the earlier `SURVEY.md`".
- Existing `Dockerfile`: Python 3.12-slim base, installs `poppler-utils` and uses `uv sync --frozen`. No `LD_LIBRARY_PATH` or SQLite-extension-loading configuration.
- `backend/db/database.py` (existing): not read here, but the standard `create_engine("sqlite:///...")` does **not** enable extension loading. `sqlite-vec` requires `connection.enable_load_extension(True)` + `connection.load_extension("vec0")` (or the wheel's loader helper) at engine init.
- `tests/conftest.py:39-69` — `db_engine` uses `create_engine("sqlite:///:memory:", ...)`. The same extension-loading code must run for in-memory engines used by tests, or every test that touches the new `chunk_embeddings` virtual table will fail with "no such module: vec0".

**Reasoning.** `sqlite-vec` is described in `SURVEY.md` as "a single pip wheel" and that's true for the *Python* side — but loading the extension into a SQLite connection requires explicit setup at three points: the production engine in `backend/db/database.py`, the test in-memory engine in `tests/conftest.py`, and the CLI's direct-SQLite usage if any. The Dockerfile may also need a `RUN` step to verify the wheel includes the platform's compiled `.so` (linux/arm64 vs linux/amd64 vary). None of this is hand-waveable.

**Recommended change.** Brainstorm should add a "Pre-work" item: "Extend `backend/db/database.py` to load `sqlite-vec` on every new connection (via SQLAlchemy event hook `connect`); mirror in `tests/conftest.py`'s `db_engine` fixture; validate platform wheels on linux/amd64 + linux/arm64 base images; document in `ARCHITECTURE.md` section 7 (Persistence boundaries) as an explicit dependency of the SQLite engine."

---

### MEDIUM-4 — `_RETRY_LLM` reuse is asserted but it's a chat-LLM retry policy, not a general-purpose one

**Severity:** Medium
**Evidence:**
- `BRAINSTORM.md:220` — "The `_RETRY_LLM` decorator and JSON helper apply unchanged."
- `_RETRY_LLM` catches `anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.InternalServerError, openai.RateLimitError, openai.APIConnectionError, openai.InternalServerError` (`modules/llm_interface.py:53-68`).
- For embedding calls via OpenAI, the same SDK exceptions fire — *partial* reuse works.
- For Voyage (mentioned in `SURVEY.md` as a candidate embedding provider), the exception types are `voyageai.error.RateLimitError` etc., **not in the `_RETRY_LLM` tuple.**
- Open question NEXT-STEPS.md A2.1 already flags that `_RETRY_LLM` misses `OverloadedError`, `ServiceUnavailableError`, `DeadlineExceededError`.

**Reasoning.** "Applies unchanged" is true only if the embedding provider is OpenAI. Voyage adoption changes this. Also, the JSON-helper claim is wrong for the streaming path — `_extract_json_from_response` parses a complete string. Streaming responses with inline citations need a different parser (probably a partial JSON parser or a structured-citation tool-call format). The brainstorm should not assert "unchanged" without distinguishing chat vs embedding vs streaming.

**Recommended change.** Replace `BRAINSTORM.md:220` sentence with: "`LLMInterface` is extended, not reused unchanged. Concretely: (a) the embedding call path adds its own retry decorator parameterised by embedding-provider exception types; (b) the streaming chat path uses a no-retry variant per Finding MEDIUM-2; (c) `_extract_json_from_response` is unchanged but used only on the non-streaming RAG path."

---

### LOW-1 — `pdf_service` reuse claim is plausible but `markdown_processor` reuse for "library upload" is awkward

**Severity:** Low
**Evidence:**
- `BRAINSTORM.md:222` — "Existing `pdf_service` and `markdown_processor` are reused for ingesting new uploads into the library."
- `backend/services/pdf_service.py:14-45` (`get_pdf_info`) — returns page count, title, author, chapters. Useful for Paper rows.
- `modules/markdown_processor.py:50-80` (`parse_markdown`) — returns title + content + image refs. Useful for Paper rows where source is markdown.

**Reasoning.** The reuse is plausible *for metadata extraction*, but `pdf_service.generate_page_thumbnails` is upload-preview-specific (used by the page-selection UI). A library upload doesn't need page thumbnails — it just needs metadata + the PDF on disk. The brainstorm shouldn't reuse `pdf_service` wholesale; it should reuse `get_pdf_info` specifically.

**Recommended change.** Tighten the sentence: "Library upload calls `pdf_service.get_pdf_info` for metadata and `markdown_processor.parse_markdown` / `process_zip` for markdown source — but **not** thumbnail generation or chapter-page expansion, which are session-specific."

---

## Pre-work milestone proposal — "M0: RAG foundations"

Before any RAG feature code is written, these six items must land in order. Estimated 1-2 weeks of focused work. None of them produce user-visible features; all of them de-risk the survey + decompose passes that follow.

1. **`LLMInterface.stream_completion` spike.** Add a `stream_completion(prompt, system_prompt, *, on_chunk: Callable[[str], None]) -> str` method to `LLMInterface` for both providers. No retry. Document the chosen retry semantics for streaming (per MEDIUM-2). Tests via a new `mock_anthropic_stream` fixture.
2. **`EMBEDDING_CONFIG` in `config/settings.py`.** Parallel dict to `LLM_CONFIG`, keyed by embedding-provider name (`openai`, optionally `voyage`). Per HIGH-2.
3. **`sqlite-vec` engine integration.** SQLAlchemy `connect` event hook in `backend/db/database.py` that calls `enable_load_extension(True)` then `load_extension("vec0")`. Mirror in `tests/conftest.py:db_engine`. Confirm wheels load on linux/amd64 + linux/arm64. Per MEDIUM-3.
4. **`Paper` schema + Session-Paper relationship decision.** Pick Model A or Model B from CRITICAL-2 and ship the migration. Backfill (Model A) or document non-backfill (Model B).
5. **Retrieval-chunker location decision.** State explicitly whether the new chunker lives in `modules/text_chunker.py` (shared) or `backend/services/knowledge_service.py` (parallel). Per CRITICAL-1.
6. **Frontend streaming transport decision.** Pick `fetch` + `ReadableStream` + `useState` hook *or* SSE-via-`EventSource`. Document the trade-off. Per HIGH-3.

Items 1, 2, 3 are independent and can run in parallel. Item 4 blocks all RAG schema work. Items 5 and 6 unblock the survey on Axes 1 and 7 respectively.

---

## Reuse map — "new" vs. existing code

| Brainstorm calls this "new" | Existing code we actually extend / partially reuse | Reuse delta |
|---|---|---|
| Knowledge Service chunking | `modules/pdf_processor.py:144-176` (`segment_content`), `backend/services/session_service.py:607-672` (`chunk_markdown`), `:118+` (`create_page_batches`) | Likely 0% direct reuse — generation-chunking and retrieval-chunking have different chunk-size targets. Extract a shared `modules/text_chunker.py` after both ship. |
| Knowledge Service RAG generation step | `modules/llm_interface.py:246-267` (`generate_completion`), `:269-323` (`generate_structured_output`) | Extend, don't reuse. New `stream_completion` method needed (per HIGH-1). |
| Paper-library upload path | `backend/services/pdf_service.py:14-45` (`get_pdf_info`), `modules/markdown_processor.py:50-80` (`parse_markdown`) | Reuse metadata extraction only. Do **not** reuse `pdf_service.generate_page_thumbnails` for library uploads. |
| Embedding model defaults in settings | `config/settings.py:70-81` (`LLM_CONFIG`) | Do **not** extend. Add parallel `EMBEDDING_CONFIG` (per HIGH-2). |
| RAG retry policy | `modules/llm_interface.py:53-68` (`_RETRY_LLM`) | Reuse for non-streaming embeddings + non-streaming RAG generation only. Streaming gets no retry (per MEDIUM-2). |
| Frontend Library + AskLibrary pages | `frontend/src/App.tsx:31-66` (route-element pattern), `frontend/src/api/client.ts` (axios + TanStack Query module pattern) | Reuse the file-layout convention (one page = one `pages/` file + sub-components in `pages/library/`). Add new `libraryApi`, `ragApi` modules to `client.ts`. |
| Streaming Explain panel | `frontend/src/pages/ReviewPage.tsx:43-186` (TanStack Query hook composition) | **No direct reuse** — streaming is a new pattern. New `useStreamingRAG(cardId)` hook needed, distinct from `useQuery`. |
| RAG test fixtures | `tests/conftest.py:166-218` (`mock_anthropic_client`, `mock_openai_client`), `:223-239` (`tmp_pdf`), `:314-364` (`make_session`, `make_card`) | Extend in the same file. Sibling fixtures: `mock_openai_embeddings_client`, `mock_anthropic_stream`, `make_paper`, `make_chunk`, `seed_library` (per MEDIUM-1). |
| `sqlite-vec` extension | `backend/db/database.py` (existing engine init) | Extension is loaded **at engine connect time** via SQLAlchemy event hook. Not a no-op `pip install` (per MEDIUM-3). |
| Session deletion behavior | `backend/api/v1/sessions.py` DELETE route + `backend/db/models.py:82-84` cascade | Must be re-specified if Paper-Session relationship is adopted (per CRITICAL-2). Today `DELETE session` cascades to cards and removes the upload PDF. |

---

## Test-fixture extension plan (concrete additions to `tests/conftest.py`)

Add these fixtures in the existing single file, preserving the section structure already documented in `tests/conftest.py:1-24`:

```python
# ---------- Embedding SDK mocks ----------

@pytest.fixture
def mock_openai_embeddings_client(monkeypatch):
    """Replace embeddings client in modules.embedding_interface (new file).
    Shaped to satisfy `response.data[0].embedding` (OpenAI embeddings form)."""
    # patch target: modules.embedding_interface.openai.OpenAI

@pytest.fixture
def mock_voyage_client(monkeypatch):
    """If Voyage is adopted; shaped to satisfy `result.embeddings[0]`."""
    # patch target: modules.embedding_interface.voyageai.Client

# ---------- Streaming chat mocks ----------

@pytest.fixture
def mock_anthropic_stream(monkeypatch):
    """Replace `client.messages.stream` context manager.
    Yields a fake stream whose `.text_stream` is a generator over chunks."""
    # patch target: modules.llm_interface.Anthropic (extends mock_anthropic_client)

# ---------- Vector storage fixtures ----------

@pytest.fixture
def db_engine_with_vec(db_engine):
    """Wraps db_engine with sqlite-vec extension loaded.
    Required for any test that touches the chunk_embeddings virtual table."""

# ---------- RAG factories ----------

@pytest.fixture
def make_paper(db_session):
    """Factory: insert a Paper row with overridable defaults."""

@pytest.fixture
def make_chunk(db_session):
    """Factory: insert a Chunk row tied to a Paper, with default char range."""

@pytest.fixture
def make_chunk_embedding(db_session):
    """Factory: insert a row in chunk_embeddings (vec0 virtual table)."""

@pytest.fixture
def seed_library(make_paper, make_chunk, make_chunk_embedding):
    """Compose helper: insert N papers, M chunks each, deterministic embeddings.
    Returns the inserted rows so tests can assert retrieval order."""

# ---------- Retrieval result mocks ----------

@pytest.fixture
def mock_retrieval_result():
    """Pure-data: list of (chunk, score) pairs. Used by RAG-generation tests
    that bypass the embedding+search round-trip to assert prompt-building."""

# ---------- Sample data ----------

@pytest.fixture
def tmp_chunks(tmp_path):
    """Pre-tokenized text in ~512-token windows. Sibling of tmp_pdf.
    Used by chunker-correctness tests."""
```

**Invariants to preserve.** The "patch where used, not where defined" rule documented at `tests/conftest.py:18-23` applies to every new mock. The `no_real_sleep` autouse fixture covers retry tests; streaming tests need their own no-real-streaming-delay shim if real `asyncio.sleep` appears in the stream consumer.

**What does NOT belong in conftest.** Domain-specific seedings like "library with three RLHF papers" stay in the test file that needs them — same convention as the existing rule at `tests/conftest.py:12-15`.

---

## What's right in the brainstorm (don't let the critique drown these)

- The split between Knowledge Service / Concept Service / Zotero Adapter is structurally sound — they have genuinely different responsibilities and won't fight each other.
- The decision to **not** touch `prompt_evolution_service`, `anki_integration`, and the card review flow (`BRAINSTORM.md:228-230`) is exactly right. Those subsystems are orthogonal and untangling them later would be expensive.
- Reusing the existing SQLite database file (vs. a parallel vector-DB service) is the right call for the scale and matches `SURVEY.md`'s minimal-viable recommendation.
- Acknowledging Zotero PDF download is a network operation (`BRAINSTORM.md:73-74`) with sync state — this is half the right model. The other half (rate limits, partial failures) is the product-UX critique's concern.
