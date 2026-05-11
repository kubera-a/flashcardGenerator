# SURVEY — RAG Streaming + Retry Composition

> Scope: Resolve "Survey 1" from `BRAINSTORM-V2.md` (lines 152–156). Settle the transport, retry-composition, frontend-consumer, and response-shape axes for the `/api/v1/rag/query` endpoint before R2/R3 phased plans are written. Validate or refute V2's pinned positions.

## TL;DR (3-sentence summary + recommendation)

**SSE via `sse-starlette`'s `EventSourceResponse` is the right transport** — it is what every production LLM API (OpenAI, Anthropic) ships on the wire, FastAPI 0.135+ now exposes a first-class `EventSourceResponse`, and the React side gets a native-feeling consumer through `@microsoft/fetch-event-source` (which the native `EventSource` cannot match because it forbids POST and custom headers). **V2's "no mid-stream retry, surface to Regenerate button" position is correct and matches what LangChain, Vercel AI SDK, and the SDK vendors themselves do** — there is no industry-standard buffer-and-replay; mid-stream errors are propagated to the UI as an explicit failure. **V2's "bypass TanStack Query for the streaming response, use `fetch`+`ReadableStream` directly" position is correct in spirit but the concrete recommendation is sharper**: use `@microsoft/fetch-event-source` for the SSE consumer and keep TanStack Query for *non-streaming* concerns (the metadata refetch after a stream completes, citation list invalidation, history queries) — they are not mutually exclusive.

---

## Axis A — Transport protocol

### Comparison

| Option | First-byte latency | Reconnect | Browser support | Frontend complexity | Structured metadata | When right | When wrong |
|---|---|---|---|---|---|---|---|
| **SSE (text/event-stream)** | Excellent | Built-in (`Last-Event-ID`) | All modern browsers (IE11+ via polyfill) | Low–medium (native `EventSource` is limited; `fetch-event-source` better) | Excellent — multiple event types (`event:`) per stream | Server→client token streams; the "OpenAI/Anthropic on the wire" pattern | Bidirectional comms, binary payloads, sub-100ms full-duplex |
| **WebSocket** | Excellent | Manual, app must implement | All modern browsers | Medium–high (frame typing, ping/pong, reconnect logic) | Excellent (bidirectional) | Bidirectional, multi-user, binary, sub-100ms RPC | One-way token streaming (overkill) |
| **HTTP chunked + `fetch`+`ReadableStream`** | Excellent | None (must restart from scratch) | All modern browsers | Medium (must parse byte stream into messages) | Roll your own framing | Throwaway prototypes, internal tools, when SSE library cost feels excessive | Production: you reinvent SSE poorly |
| **Long-polling** | Poor (full request per chunk) | Trivial | Universal | Trivial | Trivial | Last-resort proxy/firewall fallback | Anything where SSE works |

### Production evidence

- **OpenAI Chat Completions API**, **Anthropic Messages API**, **Cohere chat**, **Mistral**: all use SSE for streaming, not WebSocket. The protocol is `text/event-stream` with `data: {...}\n\n` framing terminated by `data: [DONE]`. ([OpenAI streaming guide](https://developers.openai.com/api/docs/guides/streaming-responses))
- **Vercel AI SDK** ships its own "data stream protocol" *on top of* SSE: it adds typed events (`text-delta`, `tool-input-delta`, `error`, etc.) and an opt-in header `x-vercel-ai-ui-message-stream: v1`. ([AI SDK Stream Protocol docs](https://ai-sdk.dev/docs/ai-sdk-ui/stream-protocol))
- **FastAPI 0.135.0+** added a built-in `fastapi.sse.EventSourceResponse` and `ServerSentEvent` class with automatic keep-alive pings every 15s, `Cache-Control: no-cache`, and `X-Accel-Buffering: no` headers — exactly the production gotchas you would otherwise have to know. ([FastAPI SSE tutorial](https://fastapi.tiangolo.com/tutorial/server-sent-events/))
- **`sse-starlette`** remains the third-party de-facto on older FastAPI versions, with `shutdown_event`/`shutdown_grace_period` for graceful Uvicorn restarts and `ping_message_factory` for customisable heartbeats. ([sse-starlette README](https://github.com/sysid/sse-starlette))

### Recommendation (Axis A)

**Pick SSE via `EventSourceResponse`.** If our `fastapi` lockfile is on 0.135.0+, use the built-in `fastapi.sse.EventSourceResponse`. If not, add `sse-starlette` as a single small dep (it pre-dates the built-in and is more battle-tested at scale). Either way: keep-alive pings, `X-Accel-Buffering: no`, and disconnect detection come for free. WebSocket is overkill for unidirectional token streaming; chunked-fetch is reinventing SSE; long-polling is a last-resort and our deployment surface (local + standard cloud) does not need it.

---

## Axis B — Retry + streaming composition

### The hard problem, restated

`_RETRY_LLM` in `modules/llm_interface.py:53-68` catches typed exceptions (`anthropic.RateLimitError`, `OverloadedError`, `InternalServerError`, equivalent OpenAI types) and retries with exponential-jitter backoff (~1, 2, 4, 8s) up to 5 attempts. This works for the **synchronous** call path: the request either succeeds (we get a complete response) or raises, and tenacity re-invokes.

For streaming, the same exceptions can be raised **after** the first SSE event is sent. At that point: bytes have already crossed the wire to the client. There is no way to retry transparently without one of:

1. **Buffer-and-replay**: server buffers all emitted tokens, on mid-stream error retries the underlying call from scratch, replays buffered tokens, then resumes streaming. Forces double-decoding cost on the client and adds latency budget.
2. **Resumable streams with `Last-Event-ID`**: server-side state per stream-id, client sends `Last-Event-ID` on reconnect, server resumes from offset. Requires durable per-stream state — far out of V1 scope.
3. **Surface to user**: stream emits an `error` SSE event, the UI shows "Regeneration failed — retry?" and the user re-issues the query (which retries pre-stream as before).

### What production systems actually do

- **Anthropic Python SDK**: built-in retry runs only **pre-stream** (the SDK retries connection errors, 409, 429, ≥500 — but only for non-streaming calls; mid-stream is propagated). There is also a known bug ([anthropic-sdk-python#1258](https://github.com/anthropics/anthropic-sdk-python/issues/1258)) where mid-stream error events raise `APIStatusError(status_code=200)` instead of the semantically correct `RateLimitError(429)`/`OverloadedError(529)` — callers that switch on status code get the wrong answer. The error *type* in the body is correct; status code is not.
- **OpenAI Python SDK**: mid-stream errors are surfaced as a generic `"An error occurred during streaming"` `APIError` ([openai-python#1160](https://github.com/openai/openai-python/issues/1160)). The SDK does **not** retry once the stream has started.
- **LangChain `RunnableWithFallbacks` / `RunnableRetry`**: explicitly do not implement streaming-aware retry. Streaming through `RunnableWithFallbacks` falls back to the base-class streaming behaviour which does not stream from primary or fallback ([langchainjs#6026](https://github.com/langchain-ai/langchainjs/issues/6026)). The proposed pattern is "try to get the first chunk from each runnable in sequence; once a stream starts, you are committed." Mid-stream recovery is acknowledged as unsupported.
- **Vercel AI SDK**: the data stream protocol defines `{"type":"error","errorText":"..."}` and `{"type":"abort","reason":"..."}` as terminal events. `useChat`/`useCompletion` surface them to the consumer via an `error` field — the React component decides whether to show a retry button. No automatic recovery.
- **LlamaIndex**: same pattern — streaming wrappers expose generators; mid-stream exceptions propagate.

### Is there a buffer-and-replay industry standard?

**No.** Buffer-and-replay is something a small minority of bespoke systems do (the canonical example is Slack's resumable websocket protocol, which is not LLM-specific). Across the LLM-streaming ecosystem, the universal pattern is **(a) retry pre-stream only**, **(b) surface mid-stream errors as an error event**, **(c) hand control to the UI for a user-initiated Regenerate**. V2's pinned position is the same position every other production LLM stack has converged on.

### Recommendation (Axis B)

**Confirm V2's position. Implement as:**

1. Keep `_RETRY_LLM` for the **non-streaming** code paths (existing `generate_structured_*` calls). No change.
2. For the streaming `/api/v1/rag/query` endpoint, do **not** apply `_RETRY_LLM` to the SDK stream call. Reason: tenacity wraps a callable that returns a value, but the streaming call returns an async generator — wrapping it means the *generator creation* is retried (cheap, useful for pre-stream connection errors) but mid-stream yield failures are not retried (correct). Practically, you can keep tenacity on a *wrapper* that opens the stream and yields the first chunk (this gives you pre-stream retry), then transitions to "raw yield" mode for the rest. But the simpler version is: do not wrap streaming at all; let pre-stream errors surface to the endpoint handler, which returns HTTP 503/429 *before* the stream starts; mid-stream errors emit an SSE `error` event.
3. On the React side, an error event flips `state.error = "..."` and renders a `<RegenerateButton />`. Clicking it re-issues the same query (which gets a fresh pre-stream retry budget).
4. **Workaround for the Anthropic SDK bug**: in the streaming handler, do not check `exc.status_code`. Catch `anthropic.APIStatusError` broadly and inspect `exc.body['error']['type']` (`'overloaded_error'`, `'rate_limit_error'`, `'api_error'`) for telemetry classification. This is robust regardless of when Anthropic ships the upstream fix.

---

## Axis C — Frontend consumer (React 19 + TanStack Query v5)

### Comparison of consumer libraries

| Library | Streaming model | TanStack Query integration | Auth / POST / headers | Maintained | Notes |
|---|---|---|---|---|---|
| **Native `EventSource`** | Built into browser | None | **GET only**, no custom headers, no body | W3C standard | Auto-reconnect with `Last-Event-ID`; `withCredentials: true` enables CORS cookies |
| **`@microsoft/fetch-event-source`** | SSE on top of `fetch` | None (manual) | POST, custom headers, request body, retry control | Active (Microsoft / Azure org) | Page-Visibility-API integration: closes when tab hidden, retries with `Last-Event-ID` when visible. Drop-in better `EventSource` |
| **`fetch` + `ReadableStream` (raw)** | DIY | None | Anything fetch can do | N/A | Most code; you re-implement SSE framing |
| **TanStack Query `experimental_streamedQuery`** | Accumulates `AsyncIterable` chunks into an array | Native — gives you `useQuery` semantics | Not opinionated (you supply `streamFn`) | TanStack ([docs](https://tanstack.com/query/v5/docs/reference/streamedQuery)) | Designed to **hide chunked nature**: state stays `pending` until first chunk, then `success` with `fetching` until end. Not designed to react to each chunk |
| **Vercel AI SDK `useChat` / `useCompletion`** | Vercel data-stream protocol on top of SSE | Replaces TanStack Query entirely (own message state) | Configurable | Vercel; very active | Backend must emit Vercel's typed events (`text-delta`, `error`, etc.) with header `x-vercel-ai-ui-message-stream: v1` |

### Validating V2's "TanStack Query has no SSE" claim

V2 said: *"TanStack Query v5 has limited SSE support — use `fetch`+`ReadableStream` directly, bypass TanStack Query."* This is **mostly correct but slightly sharper than warranted**.

- TanStack Query v5 *does* have `experimental_streamedQuery`, but the maintainer ([discussion #9065](https://github.com/TanStack/query/discussions/9065)) explicitly says it is "designed to hide the complexities of a chunked response from TanStack Query, **not** to react to each chunk as it arrives." For token-by-token LLM streaming where every delta should hit the UI, this is the wrong shape.
- For our specific UX (live token rendering), `experimental_streamedQuery` is not the right primitive. V2's instinct to bypass is correct.
- **However**: TanStack Query still has value for **non-streaming siblings** of the streaming endpoint: the citation list refetch after the stream finishes, the session/history queries, the cache invalidation when a new RAG answer is recorded. These remain `useQuery` calls.

### The Vercel AI SDK question

`useChat` and `useCompletion` are **not tied to Vercel's server runtime** — the [Stream Protocol docs](https://ai-sdk.dev/docs/ai-sdk-ui/stream-protocol) explicitly support custom Python/FastAPI backends, and Vercel ships a [FastAPI template](https://vercel.com/templates/next.js/ai-sdk-python-streaming) doing exactly this. The requirement is: emit the Vercel data-stream protocol (typed JSON events) with the `x-vercel-ai-ui-message-stream: v1` header, and call `toUIMessageStreamResponse()` equivalent on the server side.

The trade-off is **conformance cost**: if we pick `useChat`, our backend must speak Vercel's protocol exactly (text-start, text-delta, text-end, tool-input-start, etc.). For a single-purpose RAG endpoint that only streams text + a final citations event, this is over-engineered. If we ever build a chat UI with tool calls and multi-step reasoning, revisit.

### Recommendation (Axis C)

**Use `@microsoft/fetch-event-source` directly. Keep TanStack Query for non-streaming queries.**

Concretely:
- Streaming path: `useState` for the in-flight tokens + `useEffect` to open the `fetchEventSource` connection. On `onmessage`, accumulate tokens. On `error` SSE event, flip state.
- Citation list / answer-history queries: `useQuery` as usual.
- Post-stream invalidation: `queryClient.invalidateQueries({ queryKey: ['rag-history'] })` from the stream's `onclose`.
- **Do not** adopt Vercel AI SDK in V1 — wait until we have a tool-using chat UI to justify the protocol conformance.

---

## Axis D — Backwards-compatible response shape

### Options

| Option | URL surface | Server complexity | Client complexity | Forward-compat |
|---|---|---|---|---|
| **Same URL, Accept-header branching** (`application/json` vs `text/event-stream`) | `/api/v1/rag/query` | Two response paths in one handler | Two client paths but symmetric | Standard pattern (RFC 9110); easy to add a third format |
| **Two URLs** (`/rag/query` and `/rag/query/stream`) | Two routes | Duplicated route boilerplate | Clear separation | Each route is independently versioned |
| **Streaming-only** (non-streaming = one big event at end) | One route | One path | Forces all clients to parse SSE | Hostile to cron jobs, server-to-server clients |

### Recommendation (Axis D)

**Two URLs.** `/api/v1/rag/query` returns JSON. `/api/v1/rag/query/stream` returns SSE. Rationale:

1. **R2 ships first as JSON**, R3 layers streaming on top — having two URLs lets R3 add the streaming route without touching the JSON handler. Lower risk during the staged rollout.
2. The OpenAPI schema becomes truthful: the streaming endpoint's response model is `text/event-stream`, the JSON endpoint's is `RAGAnswer`. Accept-header branching makes the OpenAPI schema lie about the response type.
3. Existing testing patterns (`TestClient.get(...).json()`) continue to work for the JSON endpoint without special-casing. SSE testing (see touchpoint 3 below) is isolated to the streaming endpoint's test file.
4. Cost of duplication is negligible — both handlers share the retrieval pipeline, only the response-emission step differs.

This refutes the "Accept-header branching" instinct that V2 didn't pin. It's a textbook pattern, but here the staged-rollout argument wins.

---

## Integration touchpoints

### Touchpoint 1 — `StreamingResponse`/`EventSourceResponse` × `tenacity` composition

`tenacity.@retry` wraps a callable and re-invokes on failure. `StreamingResponse`/`EventSourceResponse` consumes an **async generator**. Two valid composition patterns:

**Pattern A (recommended): retry the *generator-construction* call, not the iteration.**
```python
@_RETRY_LLM
async def _open_anthropic_stream(client, **kwargs):
    # This raises pre-stream errors (RateLimitError on initial 429,
    # APIConnectionError on TCP failure). Tenacity retries these.
    return client.messages.stream(**kwargs)

async def rag_stream_generator(...):
    stream_ctx = await _open_anthropic_stream(...)  # pre-stream retry
    async with stream_ctx as stream:
        async for event in stream:
            yield ServerSentEvent(data=event.delta, event="token")
        # mid-stream exceptions here are NOT retried; they raise
        # out of the generator and become an SSE error event
```

**Pattern B (also valid): tenacity is irrelevant to streaming.**
Don't decorate the streaming entry point at all. Anthropic and OpenAI SDKs already do 2 internal retries on connection errors before they ever yield a stream object — for V1 that internal retry budget is enough. Only the non-streaming generate-card paths need our custom tenacity wrapper.

**Pick A** if we want consistent retry policy across streaming and non-streaming. **Pick B** if we want to minimise composition surprise. Difference is marginal.

### Touchpoint 2 — CORS + SSE

Existing `backend/main.py:64-69` already wires `CORSMiddleware` with origins from `CORS_ALLOWED_ORIGINS`. The CORS spec treats SSE as a regular HTTP request, **so no preflight is required for `GET text/event-stream`**. The single gotcha:

- If the frontend opens the stream with `withCredentials: true` (necessary if we ever put auth cookies on SSE), the server must set `Access-Control-Allow-Credentials: true` **and** `Access-Control-Allow-Origin` to an explicit origin (not `*`). FastAPI's `CORSMiddleware` with `allow_credentials=True` does this correctly.
- If we use `@microsoft/fetch-event-source` with POST (to send the query body), there **is** a preflight (POST with `Content-Type: application/json` is non-simple). The existing CORS middleware handles it as long as `allow_methods=["*"]` and `allow_headers=["*"]` (or the explicit list includes `Content-Type`).

**Action**: verify `backend/main.py` CORS config includes `POST` in `allow_methods` and `Content-Type` in `allow_headers`. No new code required.

### Touchpoint 3 — Testing streaming endpoints with FastAPI `TestClient`

`TestClient` (built on httpx) supports streaming via the `.stream()` context manager and `.iter_lines()` / `.iter_bytes()`. The standard pattern:

```python
def test_rag_stream_emits_tokens(client: TestClient):
    with client.stream("POST", "/api/v1/rag/query/stream", json={"q": "..."}) as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        chunks = []
        for line in r.iter_lines():
            if line.startswith("data: "):
                chunks.append(line[6:])
            if len(chunks) >= 3:  # asserting first 3 tokens is enough
                break
        assert chunks  # at least one token came through
```

For async-mode tests use `httpx.AsyncClient(transport=ASGITransport(app=app))` with `aiter_lines()`. Known gotcha: `iter_content(chunk_size=None)` infinite-loops in `TestClient`; pin a chunk size or use `iter_lines()`. ([FastAPI issue #2386](https://github.com/fastapi/fastapi/issues/2386))

For testing the **mid-stream error path**, monkeypatch the LLM call to yield N tokens then raise `anthropic.OverloadedError`. Assert the response stream ends with an SSE `event: error` frame.

---

## Sources

**Transport (Axis A)**
- [FastAPI Server-Sent Events tutorial](https://fastapi.tiangolo.com/tutorial/server-sent-events/) — built-in `EventSourceResponse` (FastAPI 0.135+), keep-alive, `X-Accel-Buffering`
- [sse-starlette README (sysid/sse-starlette)](https://github.com/sysid/sse-starlette) — production features over StreamingResponse
- [AI SDK Stream Protocol](https://ai-sdk.dev/docs/ai-sdk-ui/stream-protocol) — Vercel data-stream protocol, FastAPI compat
- [FastAPI streaming responses guide (Random Thoughts, 2025)](https://hassaanbinaslam.github.io/posts/2025-01-19-streaming-responses-fastapi.html)

**Retry + streaming (Axis B)**
- [anthropic-sdk-python#1258 — mid-stream SSE errors set status_code=200](https://github.com/anthropics/anthropic-sdk-python/issues/1258)
- [openai-python#1160 — generic error message on mid-stream failures](https://github.com/openai/openai-python/issues/1160)
- [LangChain RunnableWithFallbacks docs (Python)](https://python.langchain.com/api_reference/core/runnables/langchain_core.runnables.fallbacks.RunnableWithFallbacks.html)
- [langchainjs#6026 — RunnableWithFallbacks doesn't implement streaming](https://github.com/langchain-ai/langchainjs/issues/6026)
- [Claude API errors page](https://docs.anthropic.com/en/api/errors)
- [OpenAI streaming responses guide](https://developers.openai.com/api/docs/guides/streaming-responses)

**Frontend (Axis C)**
- [TanStack Query streamedQuery docs](https://tanstack.com/query/v5/docs/reference/streamedQuery)
- [TanStack discussion #9065 — streamedQuery feedback](https://github.com/TanStack/query/discussions/9065)
- [TanStack discussion #418 — supporting EventSource/SSE](https://github.com/TanStack/query/discussions/418)
- [@microsoft/fetch-event-source on npm](https://www.npmjs.com/package/@microsoft/fetch-event-source)
- [Azure/fetch-event-source GitHub](https://github.com/Azure/fetch-event-source)
- [LogRocket — Using Fetch Event Source in React](https://blog.logrocket.com/using-fetch-event-source-server-sent-events-react/)
- [Vercel AI SDK Python streaming template](https://vercel.com/templates/next.js/ai-sdk-python-streaming)

**Integration touchpoints**
- [FastAPI CORS tutorial](https://fastapi.tiangolo.com/tutorial/cors/)
- [FastAPI TestClient reference](https://fastapi.tiangolo.com/reference/testclient/)
- [fastapi#2386 — chunksize=None infinite loop in TestClient](https://github.com/fastapi/fastapi/issues/2386)
- [fastapi#9126 — testing streaming async responses with httpx.AsyncClient](https://github.com/fastapi/fastapi/discussions/9126)
- [httpx-sse (florimondmanca/httpx-sse)](https://github.com/florimondmanca/httpx-sse) — useful for SSE integration tests outside TestClient

---

## Open questions the survey can't resolve

1. **Per-stream rate-budget accounting.** When a stream fails mid-way and the user clicks Regenerate, the second attempt consumes another full pre-stream retry budget (5 attempts). With determined user re-clicks, a sustained 429 storm at the provider could trigger 5N retries server-side. V1 is single-user-localhost so this is theoretical; in v2 multi-user the answer is likely a per-IP/per-user circuit breaker layered above tenacity. Punt to v2.
2. **Concurrent streaming sessions per worker.** Uvicorn's default `--workers 1` + ASGI gives us cooperative scheduling, but a slow client holding a stream open blocks an event-loop slot. For a single-user app this is fine; deployment guidance for v1.5 with Zotero auto-import (long-running background work) needs revisiting.
3. **The Anthropic mid-stream status_code=200 bug timeline** ([anthropic-sdk-python#1258](https://github.com/anthropics/anthropic-sdk-python/issues/1258)) — fix PR #1264 was open as of last check; if/when it lands, the recommended workaround (`inspect exc.body['error']['type']`) becomes unnecessary but is forward-compatible regardless.
4. **`experimental_streamedQuery` graduation.** TanStack ships it as experimental. If it graduates with a "react to each chunk" mode (currently scoped out), the Axis C recommendation could simplify. Re-check at next major version.
5. **HTTP/2 streaming behaviour behind specific reverse proxies.** Cloudflare, Vercel Edge, Nginx all have documented SSE gotchas (`X-Accel-Buffering: no` solves Nginx; Cloudflare buffers under some conditions). The deployment target for v1 is local-only — revisit if we ever host publicly.
