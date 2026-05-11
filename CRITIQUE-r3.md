# Critique: R3 — SSE streaming + Ask Library page

Multi-lens review of the diff `feature/rag-r2-explain..feature/rag-r3-streaming`
(commits `6b9de7d` impl + `b5c7565` REVIEW). Four lenses:

- **(A) Streaming correctness** — `query_stream` async generator, event
  ordering, mid-stream error classification, AsyncIterator cleanup.
- **(B) API design + tests** — `POST /rag/query/stream` body contract,
  sse-starlette choice, `TestClient.stream()` patterns, four scenarios.
- **(C) Frontend streaming** — `rag-stream.ts` config, ExplainPanel
  streaming-then-JSON-fallback, AskLibraryPage stream-only design,
  citation chip race conditions.
- **(D) Test quality + duplication** — duplicated `makeStreamScript`,
  event-ordering assertions, fetch-event-source mocking faithfulness,
  AbortController test coverage, AskLibrary a11y.

Findings ranked by severity (critical → high → medium → low → nit).

---

## Findings

### 1. `anthropic.APIStatusError` catch masks subclass-specific pre-stream errors

**Category:** Robustness — Correctness bug introduced by R3
**Severity:** Critical
**Lens:** (A) Streaming correctness

**What your code does:**

`backend/services/rag_service.py:537-551`:

```python
except anthropic.APIStatusError as exc:
    err_type = _classify_anthropic_error(exc)   # reads body.error.type
    yield {"type": "error", "data": f"upstream_error: {err_type}"}
    return
except (
    anthropic.RateLimitError,
    anthropic.APIConnectionError,
    anthropic.InternalServerError,
    openai.RateLimitError,
    ...
) as exc:
    yield {"type": "error", "data": f"upstream_error: {type(exc).__name__}"}
```

**The bug:**

`anthropic.RateLimitError`, `anthropic.InternalServerError`, and several
other 4xx/5xx exception classes **inherit from `anthropic.APIStatusError`**:

```
anthropic.RateLimitError.__mro__ →
  (RateLimitError, APIStatusError, APIError, AnthropicError, ...)
anthropic.InternalServerError.__mro__ →
  (InternalServerError, APIStatusError, APIError, AnthropicError, ...)
```

So the first `except anthropic.APIStatusError:` block matches EVERY
Anthropic 4xx/5xx exception — including pre-stream `RateLimitError`
(429), `InternalServerError` (500), `BadRequestError` (400), etc. The
second except block (specifically catching `anthropic.RateLimitError` /
`anthropic.InternalServerError`) is **unreachable for Anthropic** —
those branches only fire for OpenAI errors.

The downstream effect: a real Anthropic 429 lands in
`_classify_anthropic_error(exc)`, which tries to read
`exc.body['error']['type']`. The body on a 429 is typically
`{"error": {"type": "rate_limit_error", "message": "..."}}` — so
sometimes you get `upstream_error: rate_limit_error` (lucky). But on
shapes without `body.error.type` (e.g. an HTML response from a proxy,
`exc.body=None`, malformed `body`), you get `upstream_error: api_error`
— the generic fallback in `_classify_anthropic_error`. The error
message loses the actual exception type that the frontend banner could
have displayed.

Worse, the SDK-bug-#1258 *premise* is: "mid-stream errors arrive as
`APIStatusError` with status_code=200." The current code applies that
classifier to ALL `APIStatusError`s, not just `status_code==200` ones,
so we conflate pre-stream and mid-stream errors. The whole point of
the body-vs-status routing was to surface the right error class —
catching the wrong superclass first defeats that.

**What production does instead:**

Reorder so the specific subclasses match first, OR gate the broad
`APIStatusError` handler by `status_code`:

```python
except anthropic.APIStatusError as exc:
    if exc.status_code == 200:
        # SDK bug #1258 — mid-stream error tunneled through HTTP 200
        err_type = _classify_anthropic_error(exc)
        yield {"type": "error", "data": f"upstream_error: {err_type}"}
    else:
        # Real HTTP status code — use the type name (RateLimitError, etc).
        logger.warning("RAG stream Anthropic HTTP %d: %s",
                       exc.status_code, type(exc).__name__)
        yield {"type": "error", "data": f"upstream_error: {type(exc).__name__}"}
    return
except (anthropic.APIConnectionError,
        openai.RateLimitError, openai.APIConnectionError,
        openai.InternalServerError, openai.APIError) as exc:
    ...
```

The `RateLimitError` / `InternalServerError` entries in the second
tuple can be dropped (they're now reachable, but the first handler
covers them).

**Why it matters:**

The R3 review-doc claims the body-vs-status classification is the
defining contribution of this milestone (§3 "Anthropic mid-stream
errors: the SDK raises `APIStatusError` with `status_code=200`"). The
test for it (`test_stream_mid_stream_overloaded_error_emits_error_event`)
constructs an `APIStatusError` with `status_code=200`, so it passes.
But there is NO test for an Anthropic *pre-stream* 429 — that's the
case where the current code silently routes through the wrong handler.
Cycle 2 of M5/M6/M7/R0/R1/R2 each caught issues like this; this is
that pattern again.

**The improvement:**

1. Add `status_code == 200` gating inside the broad handler.
2. Add a regression test: construct an `anthropic.RateLimitError` with
   a real 429 response, patch the stream to raise it pre-token,
   assert the error event reads `upstream_error: RateLimitError`.

---

### 2. `openWhenHidden: true` contradicts its own code comment (potentially-stale doc)

**Category:** Code clarity — load-bearing comment contradicts the value
**Severity:** Medium
**Lens:** (C) Frontend streaming

**What your code does:**

`frontend/src/api/rag-stream.ts:88-94`:

```ts
// Default `@microsoft/fetch-event-source` reconnects on any
// connection drop. For RAG we don't want that: a mid-stream
// failure surfaces as `event: error` and the user clicks
// Regenerate. Returning `false` from `openWhenHidden` keeps
// the stream open in background tabs (the answer arrives even
// if the user switches away momentarily).
openWhenHidden: true,
```

**The bug:**

The comment says *"Returning `false` from `openWhenHidden` keeps the
stream open"*, but the value is `true`. Both clauses are wrong:

1. Per `@microsoft/fetch-event-source` docs, `openWhenHidden`
   defaults to `false`. Default behaviour is *to close* the
   `fetchEventSource` when `document.visibilityState === "hidden"`.
   Setting it to `true` keeps the stream open when the tab is
   backgrounded.
2. The comment's first half ("Default ... reconnects on any
   connection drop") describes a different option entirely —
   default-retry behaviour, which is controlled by the `onerror`
   handler return value (you handle this correctly by re-throwing).

So either:
- The code is right (`true` = stay-open-on-hidden) and the comment is
  garbled (should drop the "Returning `false`" sentence).
- Or you intended `false` (close on hidden) but wrote `true`.

The intent in `SURVEY-rag-streaming` §Axis C is "stream stays open in
background tabs" → so `true` is correct. **Just fix the comment.**

**What production does instead:**

```ts
// Override the library default: keep streaming when the tab is
// hidden. The answer should still arrive if the user switches
// to another tab mid-stream (e.g. to look up a related paper).
// Note: this does NOT change retry behaviour — that's controlled
// by re-throwing in `onerror`.
openWhenHidden: true,
```

**Why it matters:**

Cycle 1 reviewers spotted this on first read. A doc that contradicts
the code is a debugging trap — future readers will assume the comment
is right and the code is wrong (or vice versa). For a load-bearing
configuration choice (the implementer flagged this as fragile), the
comment has to match.

**The improvement:**

Rewrite the comment block as above. No code change required.

---

### 3. State flicker on Regenerate / mid-stream cancellation (stale-closure)

**Category:** Robustness — Concurrency / state staleness
**Severity:** Medium-High
**Lens:** (C) Frontend streaming

**What your code does:**

`frontend/src/pages/AskLibraryPage.tsx:65-108` and
`frontend/src/pages/review/ExplainPanel.tsx:78-133`:

Both pages do the same dance for Regenerate:

```ts
const runStream = useCallback(async (...) => {
  cancelInFlight();                  // aborts the OLD abortRef.current
  const ac = new AbortController();  // creates a NEW ac
  abortRef.current = ac;
  setAnswerText('');
  ...
  setIsPending(true);                // marks NEW stream pending
  try {
    await streamRagQuery(..., ac.signal);
  } catch (err) {
    if (ac.signal.aborted) {         // ← closure: refers to the LOCAL ac
      setIsPending(false);           // ← BUG: this fires AFTER new stream's setIsPending(true)
      return;
    }
    ...
  }
});
```

**The bug:**

When user clicks Regenerate mid-stream:

1. `cancelInFlight()` aborts the OLD `ac`. The OLD `streamRagQuery`
   promise will reject with `AbortError` on the next microtask.
2. New `ac` is created. `setIsPending(true)` fires.
3. New `streamRagQuery(...)` is awaited (long-running).
4. The OLD runStream's catch block runs (microtask). Its `ac`
   variable, captured in closure, is the OLD `ac` — so
   `ac.signal.aborted` is `true`. It runs `setIsPending(false)`
   then `return`.
5. State: `isPending = false`. The user sees the "Generating
   explanation..." indicator vanish briefly, then re-appear once the
   new stream's first token arrives (which itself triggers a render
   showing the partial answer, masking the flicker — but on slow
   connections the flicker is visible for 100-500ms).

This is a stale-closure race: the OLD runStream's catch should NOT
mutate state once a NEW runStream has taken over. The standard fix is
to guard mutations with the abortRef identity:

```ts
} catch (err) {
  if (abortRef.current !== ac) return;  // ← we're no longer the active stream
  if (ac.signal.aborted) { ... }
  ...
}
```

**What production does instead:**

`react-query`, `swr`, and React-conventional code use the
`abortRef.current !== ac` guard pattern. Same idea is in the React
docs under "you might not need an effect: fetching data".

**Why it matters:**

For a single click of Regenerate, the flicker is mild. But:

- Rapid double-click Regenerate (a panicky user) → multiple OLD
  catches fire, each setting `setIsPending(false)` after a NEW one
  set `(true)`. Indicator strobes.
- The same applies to `onDone` callbacks from the OLD stream's
  `streamRagQuery`. If the OLD library somehow fires `onDone` after
  abort (it shouldn't, but you don't control the library), it would
  set `isPending(false)` on the NEW stream's state.
- AskLibraryPage has the same bug — same pattern.

The state-staleness was a recurring theme in CRITIQUE-r2 (#3
`handleCloseCitation` memoisation). Adding the `abortRef.current !==
ac` guard is the same class of fix.

**The improvement:**

Add an identity guard at the top of each callback inside `runStream`'s
handlers AND the catch block:

```ts
const isActive = () => abortRef.current === ac;

await streamRagQuery(body, {
  onRetrieved: () => { if (isActive()) setRetrievedReady(true); },
  onToken: (t) => { if (isActive()) setAnswerText(prev => prev + t); },
  onCitations: (cs) => { if (isActive()) setCitations(cs); },
  onError: (msg) => { if (isActive()) setStreamError(msg); },
  onDone: () => { if (isActive()) { setIsPending(false); abortRef.current = null; } },
}, ac.signal);

} catch (err) {
  if (!isActive()) return;
  if (ac.signal.aborted) { setIsPending(false); return; }
  ...
}
```

---

### 4. Streaming answer text has no `aria-live` region

**Category:** Accessibility — Screen reader experience
**Severity:** Medium-High
**Lens:** (D) Test quality + a11y

**What your code does:**

`frontend/src/pages/review/ExplainPanel.tsx:206`:
```tsx
<div className="explain-panel__answer">{answerText}</div>
```

`frontend/src/pages/AskLibraryPage.tsx:208`:
```tsx
<div className="ask-library-page__answer-text">{answerText}</div>
```

The streaming text accumulates inside a plain `<div>`. The loading
indicator (`role="status"`) is replaced by the answer — so once the
first token arrives, the `role="status"` element unmounts and the
screen reader stops announcing updates. Subsequent tokens render
silently for screen reader users.

**What production does instead:**

The `<div>` containing streaming text needs `aria-live="polite"` (or
"assertive") so AT clients announce incremental updates:

```tsx
<div
  className="ask-library-page__answer-text"
  aria-live="polite"
  aria-atomic="false"  // announce only the *delta*, not the whole thing
  role="region"
  aria-label="Answer"
>
  {answerText}
</div>
```

For a streaming chat-like UI, ChatGPT, Anthropic Claude, and Google's
Bard all wrap the answer in `aria-live="polite"`. Without it, the
streaming UX is a regression for users on screen readers vs. the R2
non-streaming version (which had the full answer drop in one render
that the AT announced once).

**Why it matters:**

The team-critique R2 already prioritised a11y (Citation panel
Escape/focus). R3 introduces a real-time text-update pattern that
needs a real-time AT pattern. Skipping aria-live makes the streaming
*invisible* to non-sighted users — they'd see the loading indicator,
then nothing, then a Regenerate button appears with no explanation.

**The improvement:**

Add `aria-live="polite"` + `aria-atomic="false"` to both answer-text
divs. Add a Vitest assertion in both ExplainPanel.test and
AskLibraryPage.test:

```ts
const answer = await screen.findByText(/multi-head attention/i);
expect(answer.closest('[aria-live]')).toHaveAttribute('aria-live', 'polite');
```

(For full coverage, also assert `aria-atomic="false"`. Without it
some screen readers re-read the entire growing accumulator after each
token, which sounds awful.)

---

### 5. Duplicated `makeStreamScript` helper

**Category:** Test quality — DRY violation flagged by implementer
**Severity:** Medium
**Lens:** (D) Test quality + duplication

**What your code does:**

Identical (modulo cosmetic comments) `makeStreamScript` helper appears
in:

- `frontend/src/pages/review/__tests__/ExplainPanel.test.tsx:35-67`
- `frontend/src/pages/__tests__/AskLibraryPage.test.tsx:24-50`

Both:
- Define the same `ScriptEvent` discriminated union.
- Define the same async iteration helper.
- Both rely on `await Promise.resolve()` to yield between events.

**What production does instead:**

Extract to a shared test utility:

`frontend/src/test/stream-script.ts`:
```ts
import type { RagStreamHandlers, StreamRetrievedItem } from '../api/rag-stream';
import type { RAGCitation, RAGQueryRequest } from '../types';

export type ScriptEvent =
  | { type: 'retrieved'; data: StreamRetrievedItem[] }
  | { type: 'token'; data: string }
  | { type: 'citations'; data: RAGCitation[] }
  | { type: 'error'; data: string };

export function makeStreamScript(events: ScriptEvent[]) {
  return async (
    _body: RAGQueryRequest,
    handlers: RagStreamHandlers,
    signal?: AbortSignal,
  ): Promise<void> => {
    for (const ev of events) {
      if (signal?.aborted) return;
      await Promise.resolve();
      switch (ev.type) {
        case 'retrieved': handlers.onRetrieved?.(ev.data); break;
        case 'token':     handlers.onToken?.(ev.data); break;
        case 'citations': handlers.onCitations?.(ev.data); break;
        case 'error':     handlers.onError?.(ev.data); break;
      }
    }
    handlers.onDone?.();
  };
}
```

Then both test files do:

```ts
import { makeStreamScript } from '../../test/stream-script';
```

**Why it matters:**

The implementer flagged this as fragile bit #1. The two copies will
drift — already, the AskLibraryPage version's comment differs
slightly. When R4 adds a new event type (the README hints at
`partial-citations`), you'll update one and forget the other. Tests
that pass-but-test-different-things are worse than no test.

**The improvement:**

Extract to `frontend/src/test/stream-script.ts`. Update both test
files to import the shared helper. Run `vitest --coverage` and the
build after to confirm.

---

### 6. AskLibraryPage has no JSON fallback (asymmetric with ExplainPanel)

**Category:** Architecture — Surface asymmetry
**Severity:** Medium (defensible, but worth flagging)
**Lens:** (C) Frontend streaming

**What your code does:**

ExplainPanel falls back from stream-failure → `ragApi.query()` JSON
endpoint:

```ts
} catch (err) {
  if (ac.signal.aborted) { ... return; }
  ...
  try { await runFallbackJsonQuery(); }
  catch (jsonErr) { setStreamError(getErrorMessage(jsonErr)); }
}
```

AskLibraryPage does NOT:

```ts
} catch (err) {
  // Ask Library doesn't have a JSON fallback (R3 ships streaming
  // as the only path for /ask). Surface the connection failure
  // as an error banner; Regenerate reissues.
  ...
}
```

**The concern:**

The architectural asymmetry has a real implication: when an old proxy
strips `text/event-stream` (which is the canonical reason for the
JSON fallback per the implementer's notes), ExplainPanel transparently
recovers and the user sees a one-shot answer. AskLibraryPage shows
"RAG stream failed: ..." and a Regenerate button — but clicking
Regenerate will fail the same way (the proxy hasn't changed). The
user is stuck.

**What production does instead:**

Two equally defensible options:

(a) **Add the JSON fallback to AskLibraryPage too** — same as
ExplainPanel, with `top_k: 8` and `paper_id: null`. The justification
("streaming-only Ask Library because the longer answers make TTFT
matter most") is fine, but the *fallback* path is for when streaming
isn't reachable — you'd still get a single round-trip experience, just
not streaming.

(b) **Document the asymmetry** with a clear user-facing error. If the
stream fails to open, show: "Streaming isn't available right now.
[Reload to try again]." Don't show a generic "RAG stream failed: 500
..." which is meaningless to a user.

**Why it matters:**

The implementer flagged this as fragile bit #4. R3 was a deliberate
choice (stream-only Ask Library), but the consequence — total
unavailability behind some networks — is heavy. Most production
RAG UIs (Perplexity, ChatGPT) fall back gracefully because deployment
environments are hostile.

**The improvement:**

Pick (a) for parity: add a `runFallbackJsonQuery` to AskLibraryPage
that calls `ragApi.query` with the same body but `paper_id: null,
top_k: 8`. The `try/catch` mirrors ExplainPanel exactly. Add a test
that mocks the stream to reject and the JSON to succeed.

If you prefer (b), at minimum surface a more user-friendly message:
`'Streaming is unavailable on your network. Try refreshing the page.'`

---

### 7. `iter_lines` vs `iter_text` in SSE tests — robustness gap

**Category:** Test fidelity — SSE framing edge cases
**Severity:** Medium
**Lens:** (B) API design + tests

**What your code does:**

`tests/api/test_rag_stream.py:213-220`:

```python
with client.stream(
    "POST",
    "/api/v1/rag/query/stream",
    json={"query": "What is attention?", "paper_id": paper.id},
) as r:
    assert r.status_code == 200, r.read().decode()
    assert r.headers["content-type"].startswith("text/event-stream")
    lines = list(r.iter_lines())
```

`_parse_sse_events(raw_lines)` then groups lines by blank-line
terminators.

**The concern:**

`iter_lines()` splits on **newlines**, but SSE's event terminator is a
**blank line** (= `\n\n` or `\r\n\r\n`). When `iter_lines()` yields
each non-empty line followed by the blank separator as an empty
string, the parser correctly groups events. BUT: the `data:` field
in SSE can contain newlines if the server emits them as multi-line
data (legal per the SSE spec — `data: foo\ndata: bar\n\n` means
`data = "foo\nbar"`). `iter_lines()` strips line breaks, so multi-line
`data:` fields lose their internal newlines.

This matters if the streamed JSON contains literal newlines in
strings. sse-starlette's default encoding doesn't split user payloads
across multiple `data:` lines (it puts the whole JSON on one
`data:` line) — so today this works. But:

- If a future change adds `\n` characters to a token (e.g. a
  multi-line code block in an answer), the test framework will
  silently strip them.
- The R3 test suite asserts `parsed["answer"] == "Attention attends
  jointly."` — a single-line string. The test won't catch
  multi-line-data corruption.

**What production does instead:**

Use `iter_bytes()` and split on the canonical SSE event boundary
(`b"\n\n"`):

```python
buf = b""
events = []
for chunk in r.iter_bytes():
    buf += chunk
    while b"\n\n" in buf:
        raw, buf = buf.split(b"\n\n", 1)
        events.append(_parse_sse_event(raw.decode()))
```

Or use the `httpx-sse` library (`from httpx_sse import iter_sse`) which
correctly handles the spec. The httpx team maintains it.

**Why it matters:**

Cycle 2 in M5/M6/R2 each caught a test-fidelity issue. This one is
latent — the suite doesn't currently fail, but the framework masks a
real-world wire-format edge case. When R4/R5 changes the prompt to
return multi-line answers (which is likely — code-block citations,
bulleted lists), the test passes but the production behaviour drifts.

**The improvement:**

Either:
(a) Replace `iter_lines()` with `iter_bytes()` + `\n\n` splitting in
`_parse_sse_events`.
(b) Add a test that streams a token containing `\n` and asserts the
client reconstructs it correctly.

Option (b) is cheaper and catches the regression.

---

### 8. `onclose` always calls `handlers.onDone()` even on terminal error event

**Category:** API design — Event semantics
**Severity:** Low-Medium
**Lens:** (C) Frontend streaming

**What your code does:**

`frontend/src/api/rag-stream.ts:145-149`:

```ts
onclose() {
  // Server closed the connection normally (after citations or
  // error events). Signal completion to the consumer.
  handlers.onDone?.();
},
```

After a terminal `error` event from the server (mid-stream
`overloaded_error` or `citation_hallucination`), the server closes
the connection. `onclose` fires → `handlers.onDone()` fires. Both
ExplainPanel and AskLibraryPage's `onDone` handler does:

```ts
onDone: () => {
  setIsPending(false);
  abortRef.current = null;
}
```

So in the error case: `onError` sets `streamError`, then `onDone`
clears `isPending`. The render shows: ErrorBanner + Regenerate
button. Fine in practice.

**But:**

The consumer can't distinguish "stream succeeded" from "stream emitted
error then closed" by `onDone` alone. They have to track whether
`onError` fired. ExplainPanel and AskLibrary both already track this
via `streamError !== null`, so no actual bug — but it's a leaky API.

**What production does instead:**

Either:
(a) Pass a `reason` to `onDone`:
```ts
onDone?: (reason: 'success' | 'error' | 'abort') => void;
```
(b) Or split `onClose` into `onSuccess` (after `citations`) and
`onError` (terminal-error-event) and remove `onDone` entirely.

**Why it matters:**

Today's code happens to work. A future caller that wants to "log
analytics on stream success" would have to introspect React state
inside `onDone`, which is awkward. The pattern of having a single
"done" callback is fragile when terminal states diverge.

**The improvement:**

Low-priority polish: thread a `reason` argument through `onDone`. Not
required for R3 correctness; flag as a follow-up.

---

### 9. `paper_id: null` is hardcoded in AskLibraryPage; no per-paper search

**Category:** Architecture — Missing feature flagged elsewhere
**Severity:** Low
**Lens:** (C) Frontend streaming

**What your code does:**

`frontend/src/pages/AskLibraryPage.tsx:79-80`:

```ts
await streamRagQuery(
  { query, paper_id: null, top_k: 8 },
```

The Ask Library page always passes `paper_id: null`. There's no UI
affordance to scope the search to a paper.

**The concern:**

The backend supports `paper_id` on the streaming route (mirrors
non-streaming). The Ask Library page (Flow 2) is intentionally
cross-library — but the user has no way to narrow it. After a user
sees a citation pointing to Paper 42, they might want to ask another
question scoped to that paper. Today they'd have to switch flows
entirely (back to the per-card Explain panel).

**What production does instead:**

Perplexity's "Focus" dropdown lets users scope a search to a single
source. Same idea here: a "Limit to" dropdown above the input.

This is a feature gap, not a bug. R3 says "stream-only Ask Library"
and "cross-library default". The implementer's intent is clear.

**Why it matters:**

Low-severity, flagged for R4/R5 planning. Not a Cycle 1 blocker.

**The improvement:**

Defer to a future milestone (likely R4 PaperDetailPage). No change in
R3.

---

### 10. `_validate_stream_body` duplicates `query_rag` validation (minor DRY)

**Category:** Idiom — DRY
**Severity:** Low (nit)
**Lens:** (B) API design

**What your code does:**

`backend/api/v1/rag.py:103-127` defines `_validate_stream_body` to
mirror the same checks as `query_rag` does inline. Two near-identical
blocks for `query.strip()` non-empty + `top_k` range.

**What production does instead:**

Extract a single helper used by both routes:

```python
def _normalize_query_body(body: RAGQueryRequest) -> str:
    query_text = (body.query or "").strip()
    if not query_text:
        raise HTTPException(422, "`query` must be a non-empty string")
    if body.top_k is not None and not (_MIN_TOP_K <= body.top_k <= _MAX_TOP_K):
        raise HTTPException(422, f"`top_k` must be between {_MIN_TOP_K} and {_MAX_TOP_K}")
    return query_text
```

Used in both `query_rag` and `query_rag_stream`.

**Why it matters:**

Cosmetic. Two surfaces, one validation rule — keep them in sync at
the type system level, not by careful copy-paste.

**The improvement:**

Refactor; covered by existing tests on both routes.

---

### 11. Missing test: AbortController abort during in-flight stream

**Category:** Test coverage gap
**Severity:** Medium
**Lens:** (D) Test quality

**What your code does:**

ExplainPanel and AskLibraryPage tests cover:
- Initial render.
- Successful stream with citations.
- Terminal error event.
- Regenerate (which internally aborts the previous stream).
- Empty `retrieved` (AskLibrary).
- Chip click → side panel (ExplainPanel).
- Escape key (ExplainPanel).

**The gap:**

There's no test that:
- Mounts the page.
- Starts a stream.
- **Unmounts before the stream completes.**
- Asserts no React state-update-on-unmounted-component warning.
- Asserts the abort signal fires correctly.

This is exactly the case the unmount cleanup `useEffect` handles. A
regression that drops the cleanup would only surface as a console
warning — easy to miss in CI.

**What production does instead:**

```ts
it('aborts the stream on unmount', async () => {
  const abortSpy = vi.fn();
  vi.mocked(streamRagQuery).mockImplementation(
    async (_body, _handlers, signal) => {
      signal?.addEventListener('abort', abortSpy);
      // Never resolve — simulate an in-flight stream.
      return new Promise(() => {});
    },
  );

  const { user, unmount } = renderWithProvidersAndUser(<AskLibraryPage />);
  await user.type(screen.getByLabelText(/^question$/i), 'q');
  await user.click(screen.getByRole('button', { name: /^ask$/i }));

  await waitFor(() => expect(streamRagQuery).toHaveBeenCalled());

  unmount();
  expect(abortSpy).toHaveBeenCalled();
});
```

**Why it matters:**

The implementer-flagged fragile bits (#3 `openWhenHidden`) interact
with AbortController. A test that verifies abort works as expected
on unmount catches half the AbortController interaction surface for
zero cost.

**The improvement:**

Add the test above to both `ExplainPanel.test.tsx` and
`AskLibraryPage.test.tsx`. Both files already import the helpers
needed.

---

### 12. `iter_lines()` lossy parsing for CR-LF terminated SSE frames

**Category:** Test fidelity — Protocol edge case
**Severity:** Low
**Lens:** (B) API design + tests

**What your code does:**

The SSE spec allows `\r\n`, `\r`, or `\n` line endings. sse-starlette
emits `\r\n`. `httpx.Response.iter_lines()` decodes and yields lines
without their terminator, so the parser sees both `\r\n` and `\n`
correctly today.

**The concern:**

If the underlying httpx behaviour changes (it has historically toggled
between including/excluding line terminators), the parser breaks
silently. The current `_parse_sse_events` strips lines with
`line.startswith("event:")` and substrings — no `.strip()`. A trailing
`\r` would break `"retrieved"` matching.

**What production does instead:**

Defensive line normalisation:

```python
def _parse_sse_events(raw_lines):
    events = []
    cur = {}
    for line in raw_lines:
        line = line.rstrip('\r')  # normalise
        ...
```

Or use the `httpx-sse` library which handles this.

**Why it matters:**

The test passes today. If httpx 1.x changes line-ending semantics,
this regresses silently. Low-frequency but the fix is one line.

**The improvement:**

`line = line.rstrip('\r')` after extracting from `iter_lines()`.

---

### 13. SSE event-order assertion is `>=` instead of exact ordered match

**Category:** Test quality — Weak ordering assertion
**Severity:** Low
**Lens:** (D) Test quality

**What your code does:**

`tests/api/test_rag_stream.py:233-237`:

```python
assert types[0] == "retrieved"
assert types.count("token") >= 3
assert types[-1] == "citations"
```

**The concern:**

The assertions check first event, count of tokens, and last event. They
do NOT verify that **all tokens come after `retrieved` and before
`citations`**. A regression that emits a token BEFORE retrieved (or
after citations) would not fail this test.

The implementer's own prompt explicitly called out "streaming tests
assert event ORDER not just count" — but the assertion only verifies
count.

**What production does instead:**

```python
# Stronger: assert the structural sequence directly.
types = [e["event"] for e in events]
assert types[0] == "retrieved"
assert types[-1] == "citations"
# All intermediate events must be 'token'.
assert all(t == "token" for t in types[1:-1])
```

Or:

```python
# Group: [retrieved] + [token]* + [citations]
import itertools
groups = [(k, list(g)) for k, g in itertools.groupby(types)]
assert groups[0][0] == "retrieved" and len(groups[0][1]) == 1
assert groups[-1][0] == "citations" and len(groups[-1][1]) == 1
assert all(k == "token" for k, _ in groups[1:-1])
```

**Why it matters:**

The test is meant to be the contract for the streaming protocol. A
test that admits malformed sequences as "passing" isn't enforcing the
contract — it's just describing happy-path arrivals.

**The improvement:**

Tighten the assertion in `test_stream_happy_path_emits_retrieved_tokens_citations`
(and the empty-retrieval test, and the error/hallucination tests) to
enforce structural ordering, not just first/last/count.

---

### 14. Hardcoded `top_k: 8` and `top_k: 3` magic constants

**Category:** Architecture — Magic numbers
**Severity:** Low (cosmetic)
**Lens:** (C) Frontend streaming

**What your code does:**

`frontend/src/pages/AskLibraryPage.tsx:80`: `top_k: 8`
`frontend/src/pages/review/ExplainPanel.tsx:78,90`: `top_k: 3`

The values come from RAG-DECISIONS.md §1, but the frontend has them
inline. If the decisions doc changes, the frontend is silently stale.

**What production does instead:**

```ts
// frontend/src/api/rag-config.ts
export const TOP_K_EXPLAIN = 3;       // single-paper Explain affordance
export const TOP_K_ASK_LIBRARY = 8;   // cross-library Ask Library
```

Then both pages import from there.

**Why it matters:**

Low. The values are unlikely to change. But config drift between
backend defaults and frontend overrides is a documented pattern in
the previous milestones (CRITIQUE-r1 §retrieval).

**The improvement:**

Optional polish — extract to a shared config file or query the backend
defaults.

---

### 15. `query_stream` async generator does not close LLM stream on cancellation

**Category:** Robustness — Resource leak under cancellation
**Severity:** Medium
**Lens:** (A) Streaming correctness

**What your code does:**

`backend/services/rag_service.py:529-536`:

```python
llm = LLMInterface()
try:
    async for chunk in llm.stream_generate_completion(
        prompt=user_prompt,
        system_prompt=system_prompt,
    ):
        accumulated += chunk
        ...
        yield {"type": "token", "data": chunk}
except anthropic.APIStatusError as exc:
    ...
```

If the SSE consumer (the FastAPI route, ultimately the browser)
disconnects mid-stream, the route's `async for event in
rag_service.query_stream(...)` raises `asyncio.CancelledError` at the
next `yield`. The `query_stream` generator should clean up the LLM
stream — but it has no `try/finally` or explicit `aclose()`.

**The concern:**

`LLMInterface.stream_generate_completion` IS wrapped in `async with`
for both providers (per the docstring referencing CRITIQUE-r0 #C3), so
the SDK's __aexit__ DOES fire on cancellation if Python's generator
finalization kicks in. **But** Python's `async for` driving generator
cleanup on `CancelledError` is only guaranteed if the outer code
properly closes the generator. FastAPI / sse-starlette do invoke
`aclose` on the outer generator on disconnect, so the propagation
chain is:

1. Client disconnects.
2. sse-starlette cancels the generator task.
3. CancelledError raised at the `yield` inside `query_stream`.
4. CancelledError propagates out of `async for chunk in
   llm.stream_generate_completion(...)`.
5. `stream_generate_completion`'s `async with stream:` __aexit__ fires.
6. SDK closes the HTTP/2 stream.

The chain works **if and only if** no `except Exception:` block in
`query_stream` swallows `CancelledError`. The current code has:

```python
except Exception as exc:  # noqa: BLE001
    logger.exception("RAG stream unexpected error")
    yield {"type": "error", "data": ...}
    return
```

`CancelledError` is NOT a subclass of `Exception` in Python 3.8+
(it's `BaseException`), so this is safe. **But** the bare `except
Exception` in the retrieval block (line 470) and the broad LLM-error
catch are both also safe in Python 3.8+. So this particular concern
is theoretical for Python 3.8+; flag it as awareness, not a bug.

**What production does instead:**

Add a defensive `try/finally` and explicit `await
llm.aclose()` — or document that we rely on Python's generator
finalisation:

```python
llm = LLMInterface()
try:
    async for chunk in llm.stream_generate_completion(...):
        ...
finally:
    # Belt-and-suspenders: ensure the LLM stream is released even
    # if Python's gen-finalisation has a bad day.
    # (Today: SDK's __aexit__ fires via async-with in
    # stream_generate_completion; this is a no-op in normal flow.)
    pass
```

Actually, the existing code is fine for Python 3.8+. Just document
the assumption.

**Why it matters:**

If you ever upgrade to a Python that changes CancelledError
inheritance, or someone catches BaseException somewhere upstream, the
HTTP/2 stream leaks. Today: working as intended.

**The improvement:**

Add a one-line module comment in `query_stream`:

```python
# CANCELLATION CONTRACT: CancelledError propagates through this
# generator (Python 3.8+ — CancelledError is a BaseException, not
# Exception). The LLM stream is closed via __aexit__ inside
# stream_generate_completion's `async with`. Do NOT catch
# BaseException here.
```

---

### 16. `_classify_anthropic_error` returns a string; no exception type carried

**Category:** Idiom — Error envelope shape
**Severity:** Low (nit)
**Lens:** (A) Streaming correctness

**What your code does:**

`backend/services/rag_service.py:407-420`:

```python
def _classify_anthropic_error(exc: Exception) -> str:
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            t = err.get("type")
            if isinstance(t, str):
                return t
    return "api_error"
```

Returns just a string. The frontend renders `f"upstream_error:
{err_type}"` — opaque to the user.

**What production does instead:**

Return a typed dataclass:

```python
from dataclasses import dataclass

@dataclass(frozen=True)
class StreamErrorInfo:
    code: str             # e.g. "overloaded_error", "rate_limit_error"
    user_message: str     # e.g. "We're experiencing high demand. Please retry."
    retryable: bool       # for the Regenerate button affordance

def _classify_anthropic_error(exc: Exception) -> StreamErrorInfo:
    body = getattr(exc, "body", None)
    err_type = None
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict) and isinstance(err.get("type"), str):
            err_type = err["type"]
    if err_type == "overloaded_error":
        return StreamErrorInfo("overloaded_error",
                               "We're at capacity. Try again.", True)
    if err_type == "rate_limit_error":
        return StreamErrorInfo("rate_limit_error",
                               "Rate limit hit. Wait and retry.", True)
    return StreamErrorInfo("api_error",
                           "Something went wrong. Try again.", True)
```

**Why it matters:**

The current shape pushes UX decisions to the frontend, which has to
parse the string. The `learning-docs/08-streaming-with-retry-
composition.md` (referenced) emphasises typed error envelopes — this
is a chance to walk the talk.

**The improvement:**

R4+ — wire a typed error class through the SSE protocol. R3 can
stay; flag for follow-up.

---

## Summary

| #  | Finding                                                   | Severity      | Category      | Lens |
|----|-----------------------------------------------------------|---------------|---------------|------|
| 1  | `APIStatusError` catch masks `RateLimitError`/`Internal`  | Critical      | Robustness    | A    |
| 2  | `openWhenHidden` comment contradicts value (`true`)       | Medium        | Doc/clarity   | C    |
| 3  | State flicker on Regenerate (stale-closure)               | Medium-High   | Concurrency   | C    |
| 4  | Streaming answer has no `aria-live` region                | Medium-High   | A11y          | D    |
| 5  | Duplicated `makeStreamScript` helper                      | Medium        | DRY/Tests     | D    |
| 6  | AskLibrary has no JSON fallback (asymmetric)              | Medium        | Architecture  | C    |
| 7  | `iter_lines` lossy for multi-line SSE `data:` fields      | Medium        | Test fidelity | B    |
| 8  | `onclose` always calls `onDone` even after error event    | Low-Medium    | API design    | C    |
| 9  | AskLibraryPage hardcodes `paper_id: null` (no scope UI)   | Low           | Feature gap   | C    |
| 10 | `_validate_stream_body` duplicates `query_rag` validation | Low (nit)     | DRY           | B    |
| 11 | Missing test: AbortController abort during stream         | Medium        | Test coverage | D    |
| 12 | `iter_lines()` CR-LF normalisation                         | Low           | Test fidelity | B    |
| 13 | SSE event-order assertion uses `>=`, not strict order     | Low           | Test quality  | D    |
| 14 | Hardcoded `top_k: 8` and `top_k: 3` magic constants       | Low (cosmetic)| Architecture  | C    |
| 15 | `query_stream` cancellation contract not documented        | Medium        | Robustness    | A    |
| 16 | `_classify_anthropic_error` returns bare string            | Low (nit)     | Idiom         | A    |

## Recommended fix batches (for `/critique-fix`)

**Batch 1 — Critical correctness (must fix):**
- #1 (APIStatusError ordering bug) — add `status_code == 200` gating + regression test.

**Batch 2 — High-value fixes:**
- #2 (openWhenHidden comment)
- #3 (state-flicker stale-closure) — add `abortRef.current === ac` guards in BOTH pages.
- #4 (aria-live on streaming answer) — add to both pages + tests.
- #5 (extract `makeStreamScript` to shared util)
- #11 (add AbortController unmount test in both pages)
- #13 (tighten event-order assertions)

**Batch 3 — Optional polish (defer if time tight):**
- #6 (JSON fallback for AskLibrary) — small effort, real UX value.
- #7 or #12 (SSE parser robustness) — pick one.
- #10 (extract `_normalize_query_body`).
- #15 (document cancellation contract).
- #8, #9, #14, #16 — defer to R4+.

Stop conditions for `/critique-fix`: focus on Batches 1 & 2. Defer
Batch 3 unless cycle 1 finishes early.
