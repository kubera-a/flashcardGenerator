# Critique: R3 — Cycle 2 (post-fix review)

Second-pass review after Cycle 1 fixes landed at commit `f9eca91`.
Four lenses, same as Cycle 1, focused on:

- Issues the first pass missed.
- Issues **introduced** by Cycle 1's fixes.

Six prior milestones each had Cycle 2 catch real bugs introduced by
Cycle 1. This pass found 1 real regression + 3 secondary issues.

---

## Findings

### 1. `runFallbackJsonQuery` mutates state unguarded — Cycle 1 left it untouched

**Category:** Robustness — Stale-closure race INTRODUCED by Cycle 1's partial fix
**Severity:** Medium-High
**Lens:** (b) — `isActive()` guard pattern

**What your code does:**

`frontend/src/pages/review/ExplainPanel.tsx:67-77`:

```ts
const runFallbackJsonQuery = useCallback(async () => {
  const resp = await ragApi.query({
    query: queryText,
    paper_id: paperId,
    top_k: 3,
  });
  const ans = resp.data as RAGAnswer;
  setAnswerText(ans.answer);     // ← unguarded
  setCitations(ans.citations);   // ← unguarded
}, [paperId, queryText]);
```

Cycle 1 added `isActive()` guards inside `runStream`'s handlers and
catch block — but didn't touch `runFallbackJsonQuery`. The fallback
sits in a separate `useCallback` closure and has no access to
`isActive`.

**The bug:**

Scenario:
1. User clicks Explain. Stream call rejects (e.g., proxy strips
   `text/event-stream`). Catch runs. `isActive()` is `true`. We
   begin `await runFallbackJsonQuery()`.
2. `ragApi.query` is in flight (~200-2000 ms).
3. User clicks Regenerate. A NEW `runStream` invocation runs:
   `cancelInFlight()` → `abortRef.current = null` → new `ac` →
   `abortRef.current = newAc`. New stream starts streaming tokens.
4. `ragApi.query` resolves. The OLD `runFallbackJsonQuery` runs
   `setAnswerText(ans.answer); setCitations(ans.citations);` — **with
   no `isActive()` check** — OVERWRITING the new stream's state.
5. User sees the OLD fallback's full JSON answer flash over the NEW
   stream's progressive token stream.

This is the same class of bug Cycle 1 fixed inside `runStream` — but
the fix didn't extend to the sibling callback that ALSO mutates the
same state.

**What production does instead:**

Thread `isActive` into `runFallbackJsonQuery`, OR inline the fallback
into `runStream` so it shares the closure. The threading version:

```ts
const runFallbackJsonQuery = useCallback(
  async (isActive: () => boolean) => {
    const resp = await ragApi.query({ query: queryText, paper_id: paperId, top_k: 3 });
    if (!isActive()) return;
    const ans = resp.data as RAGAnswer;
    setAnswerText(ans.answer);
    setCitations(ans.citations);
  },
  [paperId, queryText],
);

// in runStream's catch:
await runFallbackJsonQuery(isActive);
```

Or inline:

```ts
// Inside runStream's catch, after `if (!isActive()) return;`:
const resp = await ragApi.query({ ... });
if (!isActive()) return;
const ans = resp.data as RAGAnswer;
setAnswerText(ans.answer);
setCitations(ans.citations);
```

**Why it matters:**

Cycle 1's fix was advertised as "no state mutations after a Regenerate
takes over." The fallback path was overlooked — it's the only place
in ExplainPanel where state is mutated outside `runStream`'s direct
closure. The user-visible symptom (old fallback answer flashing over
new stream) is exactly the kind of bug Cycle 1 was meant to prevent.

**The improvement:**

Pass `isActive` into `runFallbackJsonQuery` (parameter or inlined).
Add a test that mocks the JSON fallback to resolve slowly while
Regenerate kicks in mid-flight; assert the new stream's text wins.

---

### 2. `if (ac.signal.aborted)` branch in catch is now unreachable dead code

**Category:** Code clarity — Dead code introduced by Cycle 1's fix
**Severity:** Low
**Lens:** (b)

**What your code does:**

`frontend/src/pages/AskLibraryPage.tsx:118-122` and
`frontend/src/pages/review/ExplainPanel.tsx:132-136`:

```ts
} catch (err) {
  if (!isActive()) return;       // (1) Cycle 1 added
  if (ac.signal.aborted) {        // (2) ← now dead
    setIsPending(false);
    return;
  }
  ...
}
```

**The analysis:**

Branch (2) is reachable only when `ac.signal.aborted === true` AND
`isActive() === true`. But the only code path that aborts `ac.signal`
is `cancelInFlight()`, which ALWAYS executes `abortRef.current = null`
immediately after the abort. So whenever `ac.signal.aborted` is true,
`abortRef.current !== ac` → `isActive()` returns false → branch (1)
returns first.

Trace exhaustively:
- Mid-stream Regenerate: new `runStream` calls `cancelInFlight()` →
  `abort()` + `abortRef.current = null` → THEN sets `abortRef.current
  = newAc`. Old stream's catch sees `abortRef.current = newAc` → not
  equal to oldAc → `isActive()` false.
- Unmount cleanup: `cancelInFlight()` → `abort()` + `abortRef.current
  = null`. Stream's catch sees `abortRef.current = null` → not equal
  to ac → `isActive()` false.

No code path leaves `abortRef.current === ac` after aborting `ac`.

**Why it matters:**

Dead code is misleading: a future reader might add a third abort
path that aborts `ac` WITHOUT touching `abortRef.current`, and assume
branch (2) handles it — but the unreachable order makes it not. Even
if removed entirely the behaviour is identical today.

That said: keeping the dead branch as a defensive guard is defensible
(a future "Cancel" button might abort `ac` directly). Either:

(a) Remove branch (2) and rely solely on `isActive()` (cleaner).
(b) Keep both and add a code comment explaining branch (2) is a
    defensive guard for future abort paths that may not touch
    `abortRef.current`.

Cycle 1's CRITIQUE doc didn't specify which; the implementation
chose (b) implicitly by leaving branch (2). Worth a comment.

**The improvement:**

Either delete branch (2) or add a comment that it's a defensive
guard for future cancellation paths. Low-priority.

---

### 3. `setAnswerText('')` in `runStream` clears the live region — AT will announce a "delete"

**Category:** Accessibility — `aria-live` interaction with reset
**Severity:** Low-Medium
**Lens:** (c) — aria-live correctness

**What your code does:**

`frontend/src/pages/AskLibraryPage.tsx:77` and
`frontend/src/pages/review/ExplainPanel.tsx:89`:

```ts
setAnswerText('');
setCitations([]);
setRetrievedReady(false);
setStreamError(null);
setIsPending(true);
```

Each Regenerate first clears the answer text. The `aria-live="polite"`
region's content goes from `"previous full answer"` → `""` → `"f"`
→ `"fi"` → ...

**The concern:**

Screen readers handle this inconsistently:
- NVDA: announces a "delete-all" event when text empties, then
  announces re-fill increments. The user hears "<old answer> was
  removed" → "<new tokens>".
- JAWS: more often skips the empty-state announcement.
- VoiceOver (macOS): announces the new content fresh.

The behaviour is technically spec-correct (the live region is
properly polite), but the user experience varies. For most users
this is fine (the empty-then-fill is brief). Worth flagging.

Production streaming UIs (ChatGPT, Bard) use a different pattern:
each token is its own `<span>` appended to the parent, with
`aria-relevant="additions"`. This avoids the empty-state announcement
because the parent text node never empties — only new spans get added.

**Why it matters:**

Low. The current implementation is correct per the WAI-ARIA spec;
the "announce delete" behaviour is at the AT vendor level. Not a
Cycle 1-introduced bug — this is a refinement of finding #4 from
Cycle 1.

**The improvement:**

Defer. If the team wants production-grade streaming a11y in R4,
switch to per-token `<span>` rendering. Today's `aria-live` is a
strict improvement over the unsupported div.

---

### 4. `_classify_anthropic_error` still callable for non-200 paths (caller is the only guard)

**Category:** Idiom — Defensive-coding boundary
**Severity:** Low
**Lens:** (a) — APIStatusError gating

**What your code does:**

`backend/services/rag_service.py:429-447`:

```python
def _classify_anthropic_error(exc: Exception) -> str:
    """Return a human-readable type tag for an Anthropic mid-stream error.

    Per SURVEY-rag-streaming §Axis B and Anthropic SDK issue #1258,
    mid-stream errors return HTTP 200 with the real error type in
    `exc.body['error']['type']`. The status code is wrong; the body
    type is right. Read the body.
    """
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        ...
```

The docstring says "for an Anthropic mid-stream error" (i.e., 200
body). But the function itself doesn't gate on `status_code == 200`
— it would happily classify any exception with a body. The only
caller (`query_stream`) gates upstream via `if exc.status_code == 200:`.

**The concern:**

If a future caller calls `_classify_anthropic_error(exc)` without
the 200 gate (e.g., a logging utility, a different endpoint), they'd
get the SDK-bug-#1258 semantics applied to a real 429 — exactly the
bug Cycle 1 fixed at the caller.

**What production does instead:**

Gate at the function level so the function's safety doesn't depend on
caller discipline:

```python
def _classify_anthropic_error(exc: anthropic.APIStatusError) -> str:
    """..."""
    if getattr(exc, "status_code", None) != 200:
        return type(exc).__name__   # The typed-name path
    body = getattr(exc, "body", None)
    ...
```

This way, the function works whether or not the caller pre-gates.

**Why it matters:**

Low. There's only one caller today; the gate is enforced. But the
"defensive coding at the boundary" idiom prevents the same bug class
from re-emerging. Cycle 1's fix is correct; this is a hardening.

**The improvement:**

Add the `status_code != 200` early-return inside
`_classify_anthropic_error`. Update the docstring.

---

### 5. Regression test name is misleading — it's labelled "pre-stream" but the LLM call is invoked

**Category:** Test clarity — Misleading docstring
**Severity:** Low (nit)
**Lens:** Cycle 1's regression-test correctness

**What your code does:**

`tests/api/test_rag_stream.py:test_stream_pre_stream_rate_limit_error_surfaces_typed_name`:

```python
def test_stream_pre_stream_rate_limit_error_surfaces_typed_name(...):
    """An Anthropic 429 pre-stream surfaces as `upstream_error: RateLimitError`.

    ...this is the pre-stream exhaust case (retry already consumed
    its budget upstream).
    """
    ...
    _patch_llm_stream(monkeypatch, [], mid_stream_exc=rate_limit)
```

The `_patch_llm_stream` mock yields zero chunks then raises. The
test calls this "pre-stream", but in the patched code path, the
async generator IS entered (the `async for chunk in
llm.stream_generate_completion(...)` loop runs zero iterations
before the exception). From `query_stream`'s perspective, the
exception is raised inside the same `try` block as mid-stream errors.

**The concern:**

The test docstring conflates two scenarios:
- True pre-stream: the exception is raised BEFORE
  `stream_generate_completion` is even invoked (e.g., from
  `LLMInterface.__init__`).
- Zero-token-then-error: the generator yields zero chunks then
  raises. This is what the test actually mocks.

Both surface as the same exception class to the catch block in
`query_stream`, so the test correctly exercises the new
`status_code != 200` branch. But the docstring leads a reader to
think "pre-stream" means "before any code is invoked."

**What production does instead:**

Clarify the docstring:

```python
def test_stream_rate_limit_error_surfaces_typed_name(...):
    """An Anthropic 429 raised before any token is yielded surfaces
    as `upstream_error: RateLimitError`.

    The `_RETRY_LLM` policy on `_open_*_stream` has already exhausted
    its retry budget by the time this exception reaches `query_stream`.
    Whether the exception fires inside the generator-open (true
    pre-stream) or just before the first yield is irrelevant — both
    surface to the same catch block with `tokens_yielded == 0`.
    """
```

Rename the test from `pre_stream_rate_limit_error` →
`rate_limit_error_with_zero_tokens` for accuracy.

**Why it matters:**

Low. The test verifies the right behaviour; the docstring overstates
the scenario. A future maintainer reading the docstring and the mock
would notice the discrepancy.

**The improvement:**

Update the docstring + rename. Pure documentation fix.

---

## Summary

| # | Finding                                                          | Severity      | Source        | Lens |
|---|------------------------------------------------------------------|---------------|---------------|------|
| 1 | `runFallbackJsonQuery` unguarded — overwrites new stream's state | Medium-High   | **INTRODUCED**| (b)  |
| 2 | `if (ac.signal.aborted)` catch branch now dead code              | Low           | INTRODUCED    | (b)  |
| 3 | `setAnswerText('')` triggers AT "delete" on reset                | Low-Medium    | Refinement #4 | (c)  |
| 4 | `_classify_anthropic_error` callable for non-200 (boundary)      | Low           | Refinement #1 | (a)  |
| 5 | Regression test docstring overstates "pre-stream"                | Low (nit)     | Cycle 1 test  | —    |

## Verdict

**One real regression** (#1) — `runFallbackJsonQuery` was overlooked
in Cycle 1's `isActive()` guard pattern. Same bug class Cycle 1
fixed in `runStream`, missed at the sibling callback. Fix is small:
thread `isActive` into the fallback (or inline it).

Findings #2-#5 are polish items (dead code, defensive gating at the
boundary, AT refinement, test docstring). Not Cycle 2 blockers.

**Recommended fix batch for `/critique-fix`:**

- **Must fix:** #1 (real regression introduced by Cycle 1).
- **Should fix:** #4 (defensive boundary; one-line change).
- **Optional:** #2 (dead-code comment), #5 (test docstring).
- **Defer to R4+:** #3 (a11y refinement to per-token spans).
