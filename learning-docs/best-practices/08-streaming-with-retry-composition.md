# 08 — Streaming + retry composition

**TL;DR:** Retry can only wrap the part of a stream that hasn't yielded bytes yet. Once the SSE response starts flushing, retries become double-streams or invisible buffers. Compose `_RETRY_LLM` around the *stream open*, not the *stream iteration*. Surface mid-stream failures as a terminal `error` SSE event and let the user click Regenerate.

## The problem

`_RETRY_LLM` (introduced in M2, see [03-bounded-retries.md](./03-bounded-retries.md)) wraps a callable that returns a value. Tenacity re-invokes on typed exceptions until success or budget exhaustion. For non-streaming calls this is the right shape — `messages.create` either returns the full response or raises, and we retry.

Streaming breaks the model: `client.messages.stream(...)` returns an async generator. The generator hasn't "returned" until it's been fully consumed. Half-way through iteration, bytes have already crossed the wire to the client. Three composition options exist; only one is safe.

### Option 1 (rejected): buffer-and-replay

Buffer every yielded token server-side. On mid-stream error, retry the underlying call from scratch, replay buffered tokens to the client, then resume streaming.

- Doubles bytes for any retry (user sees the same prefix twice).
- Forces double-decoding cost on the client.
- Erases streaming's whole point: the user's TTFB has already arrived; replaying is invisible from their perspective.

### Option 2 (rejected): resumable streams with `Last-Event-ID`

Server-side state per stream-id, client sends `Last-Event-ID` on reconnect, server resumes from offset.

- Requires durable per-stream state — out of V1 scope.
- Even Anthropic's first-party SDK doesn't do this; mid-stream errors are propagated and the caller decides.

### Option 3 (chosen): pre-stream retry only, surface mid-stream as error

`_RETRY_LLM` decorates the *stream-open* coroutine. By the time the manager yields its first text-delta, the retry boundary is behind us. Mid-stream exceptions raise out of the generator; the SSE endpoint catches them and emits a terminal `event: error` frame.

The user-facing recovery path is a **Regenerate** button — UI-level retry, not transport-level retry. This is honest about the failure mode (something went wrong, click to try again) and avoids racing two streams.

Every production LLM stack converged on this — Anthropic SDK ([#1258](https://github.com/anthropics/anthropic-sdk-python/issues/1258)), OpenAI SDK ([#1160](https://github.com/openai/openai-python/issues/1160)), LangChain (`RunnableWithFallbacks` explicitly does not retry mid-stream), Vercel AI SDK (`useChat` surfaces mid-stream errors to the consumer).

## Where this lives in our code

- **Stream open** (retried by `_RETRY_LLM`): [`modules/llm_interface.py:383-415`](../../modules/llm_interface.py) — `_open_anthropic_stream` and `_open_openai_stream`. The `@_RETRY_LLM` decorator wraps the coroutine that constructs the stream manager. Pre-stream errors (429, connection drop, 5xx on the initial POST) retry with exponential-jitter backoff.

- **Stream iteration** (NOT retried): [`modules/llm_interface.py:306-381`](../../modules/llm_interface.py) — `stream_generate_completion` does not carry the decorator. Mid-stream errors propagate to the caller.

- **SSE event composition**: [`backend/services/rag_service.py:query_stream`](../../backend/services/rag_service.py) catches typed exceptions during iteration and yields `{"type": "error", "data": "..."}` rather than re-raising. The endpoint translates this to `event: error\ndata: ...`.

- **Frontend graceful degradation**: [`frontend/src/pages/review/ExplainPanel.tsx:runStream`](../../frontend/src/pages/review/ExplainPanel.tsx) wraps `streamRagQuery` in try/catch. A `FatalStreamError` (or any pre-stream rejection) triggers a fallback to `ragApi.query`, the R2 JSON endpoint. The same query may still succeed via the JSON path if streaming was blocked by a proxy stripping `text/event-stream`.

## The Anthropic SDK quirk

Anthropic mid-stream errors return **HTTP 200** with the error embedded in the SSE body. The SDK raises `anthropic.APIStatusError(status_code=200)`. Status-code-based classification fails; the real type lives in `exc.body['error']['type']` (one of `overloaded_error`, `rate_limit_error`, `api_error`, ...).

The classifier is [`_classify_anthropic_error`](../../backend/services/rag_service.py) — defensive over malformed bodies, returning `"api_error"` when no `body.error.type` exists. The endpoint never reads `exc.status_code` for streaming calls.

When the SDK fix lands ([PR #1264](https://github.com/anthropics/anthropic-sdk-python/pull/1264)) the body-read becomes redundant but stays forward-compatible.

## The fallback-to-JSON pattern

Streaming is a UX optimization; the JSON endpoint is the truth. If the stream connection can't even open (FatalStreamError from a non-200 response or a non-`text/event-stream` content-type), the same query can still succeed via `POST /api/v1/rag/query` (R2). The frontend wraps the stream call in try/catch and dispatches to the axios path on rejection.

This pattern only protects against **pre-stream** failures. A stream that opens and then fails mid-flight does NOT trigger fallback — the user has already seen partial tokens, and re-running the query would be re-doing work the upstream might fail at again. Regenerate is the right affordance for that case, not silent retry.

## Verification

This composition is exercised in [`tests/api/test_rag_stream.py`](../../tests/api/test_rag_stream.py):

- `test_stream_mid_stream_overloaded_error_emits_error_event` — yields N tokens, raises `APIStatusError(status_code=200, body={"error": {"type": "overloaded_error"}})`, asserts the error event carries `overloaded_error`.
- `test_stream_citation_hallucination_emits_error_event` — covers the end-of-stream validation case (LLM emitted a `chunk_id` outside the retrieved set after the headers were already flushed).
- `test_stream_happy_path_emits_retrieved_tokens_citations` — the success case where no retry was needed.

The frontend side is covered in `frontend/src/pages/review/__tests__/ExplainPanel.test.tsx` (`falls back to the JSON endpoint when the stream cannot open`, `Regenerate reissues a fresh stream call`).

## Resources

- [SURVEY-rag-streaming.md §Axis B](../../SURVEY-rag-streaming.md) — full retry-composition analysis.
- [Anthropic Messages streaming docs](https://platform.claude.com/docs/en/build-with-claude/streaming).
- [Tenacity docs](https://tenacity.readthedocs.io/) — what `_RETRY_LLM` is built on.
- [`@microsoft/fetch-event-source`](https://www.npmjs.com/package/@microsoft/fetch-event-source) — the SSE consumer (the only one that supports POST + custom headers).
