# Review: R3 — SSE streaming + Ask Library page

## Status
**Phase:** in-progress (spec frozen)
**Started:** 2026-05-12 at `72abfc0` (merge-base — feature/rag-r2-explain HEAD prior to R3 branch work)
**Completed:** _pending_
**Run mode:** autonomous (phased-plan-auto)
**Learning-milestone overlap:** R3 of ROADMAP-RAG.md (Foundation gate auto-checked, see §10 of RAG-DECISIONS.md)
**Remote:** github.com:kubera-a/flashcardGenerator

---

## 1. Motivation

R2 closed with `/api/v1/rag/query` shipping a complete JSON `{answer, citations}` payload — perfectly usable but unable to honour R3's tighter TTFT target of ≤ 2.5s p95 because the whole answer (~200 words) has to land before the user sees anything. The user has to wait through the full LLM round-trip (4 s typical) before the first character paints. R3 introduces the streaming endpoint that addresses this by flushing tokens as soon as Anthropic emits them, and the Ask Library page (`/ask`) that exercises the multi-paper retrieval surface where streaming matters most (k=8, longer answers, slower first-byte without streaming).

The roadmap explicitly bundles streaming and the Ask Library page together because both depend on the same SSE plumbing (`fastapi.sse.EventSourceResponse` server-side, `@microsoft/fetch-event-source` client-side) — splitting them would mean implementing SSE twice or shipping streaming for Explain without exercising the multi-paper case. R3 also surfaces a Regenerate affordance on Explain because pre-stream-retry-only is the only sound retry composition with tenacity (per Foundation gate item #1 and SURVEY-rag-streaming §Axis B): a mid-stream failure cannot be transparently recovered, so the user-facing recovery path is an explicit button.

Strategically R3 is the milestone where the RAG product stops feeling like a JSON-API demo and becomes a chat-grade affordance. After R3 the codebase is feature-complete for the headline V1 flows; R4 layers Find-related-papers + hardening on top.

## 2. Goals & non-goals

**Goals:**
- `POST /api/v1/rag/query/stream` emitting `event: retrieved`, repeated `event: token`, one terminal `event: citations`, or a single `event: error` on mid-stream failure.
- Frontend ExplainPanel consumes streaming via `@microsoft/fetch-event-source`; renders tokens incrementally; falls back to the R2 JSON endpoint on stream connection failure.
- Regenerate button on ExplainPanel reissues the stream call (no mid-stream retry).
- New `/ask` route renders an AskLibraryPage with search input, streamed answer, citations grouped by paper_id.
- `CitationPanel` extracted to a shared component reused by both ExplainPanel and AskLibraryPage.
- Backend tests: happy-path, empty-retrieval, mid-stream OverloadedError, citation hallucination during streaming (error event, not 502).
- Frontend tests: ExplainPanel streaming success, Regenerate, fallback-to-JSON; AskLibraryPage empty/submit/error/regenerate.
- Learning-doc entry `learning-docs/best-practices/08-streaming-with-retry-composition.md` codifying the retry-composition decision.
- All four verification commands pass (pytest, frontend test:run, build, lint).

**Non-goals:**
- No mid-stream retry. Pre-stream retry only (locked decision §2.1).
- Anthropic native citations API (A3): deferred to v1.5.
- PaperDetailPage (R1's optional spill): out of R3 scope (per the user's task description; not deferred to R3).
- Migration to `createBrowserRouter` data loaders.
- Safari/iOS smoke test (manual; out of automated test scope).
- WebSocket transport, Vercel AI SDK adoption.
- Replacing R2's non-streaming `/api/v1/rag/query` — it stays as the fallback path.

## 3. Pre-execution spec  [FROZEN at 72abfc0]

### Phase 1: Backend streaming service
**Goal:** Add `async def query_stream(...) -> AsyncIterator[dict]` to `rag_service.py` yielding typed events.
**Files:** `backend/services/rag_service.py`, `backend/services/rag_prompts.py` (small streaming-aware tweak — system prompt remains; output_format reused via JSON-collect pattern).
**Verify:** `.venv/bin/python -m pytest -q tests/services/test_rag_service.py -k stream` after P3 (test code lands later; phase verifies via import + unit test of `query_stream` happy path on a stubbed LLM).
**Acceptance:**
- [ ] `query_stream(query, paper_id, top_k, user_id)` yields `{type: 'retrieved', data: [...]}`, then zero or more `{type: 'token', data: '...'}`, then `{type: 'citations', data: [...]}` OR `{type: 'error', data: '...'}`.
- [ ] Mid-stream `anthropic.OverloadedError` (or APIStatusError carrying body.error.type) caught → emits `error` event, returns. No re-raise.
- [ ] Hallucinated citation → emits `error` event with clear message; no `citations` event.

### Phase 2: Backend streaming endpoint
**Goal:** New `POST /api/v1/rag/query/stream` route wrapping `query_stream` as `sse_starlette.EventSourceResponse`.
**Files:** `backend/api/v1/rag.py`, `pyproject.toml` (add `sse-starlette>=2.0`).
**Verify:** `.venv/bin/python -m pytest -q tests/api/test_rag.py -k "not stream" 2>&1 | tail -3` — R2 endpoint still passes; new endpoint covered in P3.
**Acceptance:**
- [ ] Endpoint reuses `RAGQueryRequest` body schema.
- [ ] Returns `EventSourceResponse` with `text/event-stream` content-type.
- [ ] Same `query`/`top_k` validation as R2 endpoint (422 on empty / out-of-range).
- [ ] R2 `/rag/query` JSON path still works identically.

### Phase 3: Backend streaming tests
**Goal:** `tests/api/test_rag_stream.py` covering 4 scenarios.
**Files:** `tests/api/test_rag_stream.py` (new).
**Verify:** `.venv/bin/python -m pytest -q tests/api/test_rag_stream.py 2>&1 | tail -5` — all pass.
**Acceptance:**
- [ ] Happy-path: mocked stream emits 3 tokens, citations finalize. Test reads via `TestClient.stream()` + `iter_lines()`.
- [ ] Empty-retrieval: no chunks → `retrieved` (empty), no tokens, `citations` (empty).
- [ ] Mid-stream `OverloadedError` → at least one token, then error event, then stream closes.
- [ ] Hallucinated chunk_id → tokens flow, then error event (NOT HTTP 502 because headers flushed already).

### Phase 4: Frontend SSE client module
**Goal:** Install `@microsoft/fetch-event-source`, write `streamRagQuery()` wrapper.
**Files:** `frontend/package.json` (dep add), `frontend/src/api/rag-stream.ts` (new).
**Verify:** `npm --prefix frontend run build 2>&1 | tail -3` after writing the module (TS compile passes).
**Acceptance:**
- [ ] `streamRagQuery(body, handlers, signal?)` exported, returns Promise.
- [ ] Handlers: `onRetrieved`, `onToken`, `onCitations`, `onError`, `onDone`.
- [ ] POST + JSON body via `fetchEventSource`; aborts when `signal` aborts.

### Phase 5: Frontend ExplainPanel streaming + Regenerate
**Goal:** Refactor ExplainPanel to stream-first with fallback to JSON. Regenerate button. AbortController on unmount. Loading skeleton during retrieve phase.
**Files:** `frontend/src/pages/review/ExplainPanel.tsx`, `frontend/src/components/CitationPanel.tsx` (new, extracted).
**Verify:** `npm --prefix frontend run build 2>&1 | tail -3`.
**Acceptance:**
- [ ] On first expand, opens stream; loading state during retrieve phase.
- [ ] Token events append progressively; citations event lights up chips at end.
- [ ] Stream connection failure (e.g., handler error before first token) → fallback to `ragApi.query` JSON call.
- [ ] Regenerate button visible after success or error; reissues stream with abort of prior.
- [ ] Unmount aborts in-flight stream.

### Phase 6: Frontend AskLibraryPage
**Goal:** New `/ask` page with stream-call, citations grouped by paper_id, error/empty/regenerate states.
**Files:** `frontend/src/pages/AskLibraryPage.tsx` (new), `frontend/src/App.tsx` (route).
**Verify:** `npm --prefix frontend run build 2>&1 | tail -3`.
**Acceptance:**
- [ ] Search input + Ask button.
- [ ] Empty state copy: "Ask any question about your library."
- [ ] Stream with `paper_id=null`, `top_k=8`.
- [ ] Citations grouped per paper_id as footnotes.
- [ ] ErrorBanner with retry button on error event.
- [ ] Route registered at `/ask` in App.tsx.

### Phase 7: Frontend tests
**Goal:** AskLibraryPage tests + extended ExplainPanel tests, mocking `@microsoft/fetch-event-source`.
**Files:** `frontend/src/pages/__tests__/AskLibraryPage.test.tsx` (new), `frontend/src/pages/review/__tests__/ExplainPanel.test.tsx` (extend).
**Verify:** `npm --prefix frontend test:run 2>&1 | tail -10` — all pass.
**Acceptance:**
- [ ] AskLibraryPage: empty state, submit→stream tokens→citations grouped, error event, regenerate.
- [ ] ExplainPanel: streaming-success path, regenerate issues fresh call, fallback-to-JSON on stream failure.

### Phase 8: Learning-doc entry
**Goal:** `learning-docs/best-practices/08-streaming-with-retry-composition.md`.
**Files:** `learning-docs/best-practices/08-streaming-with-retry-composition.md` (new).
**Verify:** File exists, ≤ 1 page, references codebase by file:line.
**Acceptance:**
- [ ] Explains pre-stream-retry-only and why mid-stream retry is unsound.
- [ ] Documents Anthropic SDK quirk (status 200 mid-stream; classify via body.error.type).
- [ ] Documents fallback-to-JSON pattern.
- [ ] References `modules/llm_interface.py:306-381`, `backend/services/rag_service.py:query_stream`, `frontend/src/api/rag-stream.ts`.

## 4. Approach & design patterns

| Pattern | Rationale (one line) | Where it lives |
|---|---|---|
| Async generator yielding typed events | One-stream, multiple event-type abstraction without buffering | `backend/services/rag_service.py:query_stream` |
| Pre-stream retry, mid-stream raise | Only sound composition with tenacity over an already-flushing stream | `modules/llm_interface.py:_open_anthropic_stream` (existing); `query_stream` adopts contract |
| Two-endpoint response-shape strategy | JSON `/rag/query` and SSE `/rag/query/stream` coexist; cleaner OpenAPI, lower migration risk | `backend/api/v1/rag.py` |
| Buffer-then-validate citations | Stream tokens for TTFT, parse JSON once at end-of-stream so citation-validation still fail-fasts | `query_stream` accumulator pattern |
| Client-side fallback-to-JSON | If SSE connect fails, axios `/rag/query` is the safe degradation | `frontend/src/pages/review/ExplainPanel.tsx` |

## 5. Alternatives considered

#### Alternative: single endpoint with Accept-header branching

```python
# Rejected — header sniffs response shape
@router.post("/query")
def query(body: RAGQueryRequest, accept: str = Header("application/json")):
    if "text/event-stream" in accept:
        return EventSourceResponse(_stream_gen(body))
    return _json_path(body)

# Chosen — two URLs
@router.post("/query")          # JSON
def query_rag(body): ...
@router.post("/query/stream")   # SSE
def query_rag_stream(body): ...
```

OpenAPI tells the truth with two routes; the streaming response model is genuinely a different content-type. R2's tests don't have to grow Accept-header awareness, and R3 layered without touching R2's handler. The duplication cost is negligible — both call the same service-layer functions.

#### Alternative: WebSocket transport

```javascript
// Rejected — bidirectional pipe for a unidirectional product
const ws = new WebSocket(`ws://api/rag/query/stream`);
ws.send(JSON.stringify(body));
ws.onmessage = (ev) => { ... }
// + framing, ping/pong, reconnect logic, OpenAPI lies about it

// Chosen — SSE on top of HTTP
await fetchEventSource('/api/v1/rag/query/stream', {
  method: 'POST',
  body: JSON.stringify(body),
  onmessage(ev) { dispatch(ev.event, JSON.parse(ev.data)); },
});
```

Server→client token streaming is unidirectional — WebSocket buys nothing and pays in operational complexity (framing, ping/pong, reconnect). Every production LLM API ships SSE for this reason; the survey ([SURVEY-rag-streaming.md §Axis A](SURVEY-rag-streaming.md)) was unanimous.

#### Alternative: buffer-and-replay mid-stream retry

```python
# Rejected — buffer the whole response server-side, retry on mid-stream error
async def query_stream(...):
    buf = []
    for attempt in range(5):
        try:
            async for tok in llm.stream(...):
                buf.append(tok)
                yield tok
            return
        except OverloadedError:
            # Already sent buf to client; retry would double-stream
            for tok in buf: yield tok  # NOPE
            continue

# Chosen — pre-stream retry, mid-stream raise → SSE error event
async def query_stream(...):
    async for tok in llm.stream_generate_completion(...):  # _RETRY_LLM on open
        yield {"type": "token", "data": tok}
    # mid-stream raise → caught at call site, yields error event
```

Buffer-and-replay defeats streaming's whole purpose (you've already paid TTFB to the client; replaying doubles bytes), and resumable streams (`Last-Event-ID`) need durable per-stream state — out of V1 scope. Every production LLM stack converged on "surface mid-stream as error, UI offers Regenerate." (SURVEY-rag-streaming §Axis B.)

#### Alternative: TanStack Query `experimental_streamedQuery`

```typescript
// Rejected — accumulates chunks, stays "pending" until end
const { data, status } = useQuery({
  queryKey: ['rag', body],
  queryFn: experimental_streamedQuery({
    streamFn: () => streamRagQuery(body),
  }),
});
// status stays 'pending' until all tokens arrive — defeats TTFT

// Chosen — bypass TanStack for the stream
useEffect(() => {
  const ac = new AbortController();
  streamRagQuery(body, {
    onToken: (t) => setAnswer((a) => a + t),
    onCitations: (c) => setCitations(c),
  }, ac.signal);
  return () => ac.abort();
}, [body]);
```

`experimental_streamedQuery` is explicitly designed to "hide chunked nature" — it gives `useQuery` semantics but doesn't react per chunk. For token-by-token rendering, manual `useState` + `useEffect` is the correct primitive. TanStack Query keeps owning the non-streaming siblings (`/papers`, R2's `/rag/query` fallback).

</content>
</invoke>