# Critique: R4 — Hardening + Find-related-papers (Cycle 1)

Multi-lens review of `feature/rag-r3-streaming..feature/rag-r4-hardening`. 4 reviewer lenses: Backend Correctness, API Design + Invariants, Frontend Correctness + UX, Hardening Completeness. Findings ranked by severity.

## Findings

### 1. Bit-quantization populate gap — flipping flag on non-empty corpus silently returns zero results

**Category:** Robustness / Correctness
**Severity:** CRITICAL
**Reviewer:** Backend Correctness, Hardening Completeness

**What your code does:**

`_retrieve_bit_quantized` (`backend/services/rag_service.py:283-358`) reads from `chunk_embeddings_bit` as the coarse first stage. But `paper_service.py` (line 137) only INSERTs into `chunk_embeddings`. `paper_service` is the sole writer for both ingestion (PDF, .bib) and any backfill path the codebase ships. There is no populate path for the bit table, and no startup check to detect the missing data.

```python
# rag_service._retrieve_bit_quantized — the coarse CTE returns 0 rows
# if `chunk_embeddings_bit` is empty.
WITH coarse AS (
    SELECT chunk_id FROM chunk_embeddings_bit
    WHERE embedding MATCH vec_quantize_binary(:qvec) AND k = :coarse_k
)
SELECT ... JOIN coarse ON coarse.chunk_id = ce.chunk_id ...
```

If `USE_BIT_QUANTIZATION=true` is flipped on a corpus ingested with the flag off:
- `init_db` creates the empty `chunk_embeddings_bit` table.
- Existing chunks have rows in `chunk_embeddings` but not `chunk_embeddings_bit`.
- Every `retrieve()` call returns `[]` because the coarse CTE finds zero rows.
- The Explain panel and Ask Library both go dark with empty results — NOT an error, NOT a banner; just an empty answer with empty citations.

**What production does instead:**

Three accepted patterns:
1. **Loud startup warning**: at `init_db()` time, after creating the bit table, run `SELECT count(*) FROM chunk_embeddings_bit` vs `SELECT count(*) FROM chunk_embeddings`. If `bit_count < float_count`, log a `WARNING` (or refuse to start in strict mode): "bit-quantization is on but only N of M chunks are populated; run scripts/backfill_bit_quantization.py first."
2. **Auto-fallback at runtime**: in `_retrieve_bit_quantized`, if the coarse CTE returns zero rows AND the float32 table is non-empty, fall back to `_retrieve_float32` and log a warning.
3. **Best**: write to both tables in `paper_service` when the flag is on (mirror the insert), AND ship a backfill script + startup check.

**Why it matters:**

R4 ships the SQL surface to flip the flag. A v1.5 reader who flips it (per RAG-DECISIONS §2.2 "the documented escape hatch for 50K–250K") and re-deploys will find Explain/Ask Library mysteriously broken with no log signal. The implementer's own flag in the run notes called this out: "is this acceptable as a documented gap, or must it land in Cycle 1?" — the answer is "documented gap with a loud runtime warning at startup."

**The improvement:**

Add a startup check in `init_db()`:

```python
if USE_BIT_QUANTIZATION:
    conn.execute(text(_chunk_embeddings_bit_ddl(expected_dim)))
    conn.execute(text(_CHUNK_EMBEDDINGS_BIT_DELETE_TRIGGER))
    # Bit-quantization populate-gap warning. The bit companion table
    # is opt-in storage; if the float32 source-of-truth has rows but
    # the bit table is empty (or smaller), retrieve() will silently
    # return zero results when the flag is on. This is the runtime
    # signal v1.5 operators need before they flip the flag in prod.
    float_count = conn.execute(
        text("SELECT count(*) FROM chunk_embeddings")
    ).scalar() or 0
    bit_count = conn.execute(
        text("SELECT count(*) FROM chunk_embeddings_bit")
    ).scalar() or 0
    if float_count > 0 and bit_count < float_count:
        logger.warning(
            "USE_BIT_QUANTIZATION=true but bit table is under-populated: "
            "%d float rows vs %d bit rows. retrieve() will return empty "
            "results for chunks not in chunk_embeddings_bit. Run the "
            "backfill before relying on this flag in production.",
            float_count, bit_count,
        )
```

Also add a defensive fallback in `_retrieve_bit_quantized`: if the result list is empty AND `_retrieve_float32` would have returned non-empty, log a one-shot warning and fall back. Test that this path emits the warning.

---

### 2. `find_related_papers` knn_k can return fewer chunks than top_k * MULTIPLIER

**Category:** Correctness / Performance
**Severity:** HIGH
**Reviewer:** Backend Correctness

**What your code does:**

In `find_related_papers` (`rag_service.py:864-910`):

```python
knn_k = min(top_k * RELATED_PAPERS_OVERFETCH_MULTIPLIER, PAPER_ID_OVERFETCH_MAX)
# top_k=3 → knn_k = min(90, 400) = 90. Good.
# top_k=20 → knn_k = min(600, 400) = 400. Capped at the global ceiling.
```

The aggregation then groups by `paper_id`. The product surface is "find top-3 papers"; the test asserts `len(results) == 3` when 5 papers match. Two concrete failure modes:

(a) When the corpus has many small papers (say 500 single-chunk papers all close to the query), `knn_k=400` (top_k=20 case) returns 400 chunks across ~400 distinct papers. The aggregation produces 400 entries, sort, return top 20. Correct.

(b) When the corpus has fewer than `knn_k` ready chunks, the SQL returns all of them. The aggregation produces fewer papers than top_k. The test `test_aggregates_by_paper_returns_top_k` asserts `len(results) == 3` when exactly 6 chunks across 3 papers match — works because the SQL returned 6 chunks before the cap. But if the JOIN-side filter (`embedding_status='ready'`, `user_id`) prunes aggressively in a degraded corpus state, `knn_k` rows might map to < top_k papers — the test doesn't cover this scenario.

(c) **The real bug**: `RELATED_PAPERS_OVERFETCH_MULTIPLIER=30` is calibrated for "we want lots of chunks per paper to give aggregation a stable signal." But at top_k=20, the cap kicks in: `min(600, 400) = 400`. So the effective multiplier at top_k=20 is 20× not 30×. This was the EXACT R2 cycle-2 finding #5 (`PAPER_ID_OVERFETCH_MAX` was raised to 400 specifically because of this), but for `RELATED_PAPERS_OVERFETCH_MULTIPLIER=30` the math is different: `20 * 30 = 600 > 400`. The cap silently degrades the multiplier from 30× to 20× at the route ceiling.

**What production does instead:**

Either:
- Bump `PAPER_ID_OVERFETCH_MAX` to `MAX_TOP_K * max(PAPER_ID_OVERFETCH_MULTIPLIER, RELATED_PAPERS_OVERFETCH_MULTIPLIER) = 20 * 30 = 600`, OR
- Define a separate `RELATED_PAPERS_MAX = 600` for the related path.

Add a test that pins this: at `top_k=20`, the SQL must request `knn_k=600` (or whatever the calibrated max is), NOT 400.

**Why it matters:**

The R2 cycle-2 reviewer surfaced this exact class of bug for the single-paper path. The fix raised `PAPER_ID_OVERFETCH_MAX` to 400 specifically to honour the 20× multiplier at top_k=20. R4 adds a new 30× multiplier but reuses the same 400-row cap — re-introducing the degradation. The bug doesn't manifest at top_k=3 (the product default), so tests pass — but a power user requesting top_k=20 sees a worse signal than the constants suggest.

**The improvement:**

In `backend/services/rag_constants.py`:

```python
# Calibrate the cap to the MAX of (paper_id, related) overfetch
# multipliers at MAX_TOP_K. RAISING this is the cheap fix when adding
# a new overfetch path — leaving it at 400 silently degrades the
# higher multiplier (R2 cycle-2 #5 redux).
PAPER_ID_OVERFETCH_MAX = MAX_TOP_K * max(
    PAPER_ID_OVERFETCH_MULTIPLIER,      # 20
    RELATED_PAPERS_OVERFETCH_MULTIPLIER, # 30
)  # = 600
```

And in `tests/services/test_rag_service.py::TestFindRelatedPapers`, add `test_related_overfetch_holds_at_top_k_20` that spies on `db.execute` and asserts the bound knn_k is 600.

---

### 3. `RelatedPapersChip` mutation continues after unmount — no AbortSignal, no cleanup

**Category:** Robustness / Resource leak
**Severity:** HIGH
**Reviewer:** Frontend Correctness + UX

**What your code does:**

`RelatedPapersChip.tsx:42-47`:

```tsx
const mutation = useMutation<RelatedPapersResponse, Error, RelatedPapersBody>({
  mutationFn: async (body) => {
    const resp = await papersApi.findRelated(body);
    return resp.data as RelatedPapersResponse;
  },
});
```

No AbortSignal threaded. No `useEffect` cleanup that cancels. The component lives inside `CardEditor` which lives inside ReviewPage's card list — when the user clicks Next/Approve and the card unmounts mid-request, the axios call keeps running. On a slow network the response lands in `mutation.data`, but `useMutation` does NOT call `onSuccess` after unmount, so React Query keeps the cached result. Worse: if the user clicks the same card again (e.g., navigates back), a fresh `useMutation` instance is created — the old response is gone but the old in-flight request might still complete and warn React about state-on-unmounted-component (modern React swallows this but the request bandwidth was still wasted).

Contrast with ExplainPanel (`ExplainPanel.tsx:62-67, 181-188`) which DOES cancel:

```tsx
const cancelInFlight = useCallback(() => {
  if (abortRef.current) {
    abortRef.current.abort();
    abortRef.current = null;
  }
}, []);

useEffect(() => {
  return () => { cancelInFlight(); };
}, [cancelInFlight]);
```

The asymmetry is the worst part: a user opening Explain + Find Related back-to-back, then unmounting the card, leaks the related-papers request but cancels the explain stream.

**What production does instead:**

Plumb an AbortController through `papersApi.findRelated` (axios supports `{ signal }`) and cancel on unmount:

```tsx
const abortRef = useRef<AbortController | null>(null);

const mutation = useMutation<RelatedPapersResponse, Error, RelatedPapersBody>({
  mutationFn: async (body) => {
    abortRef.current?.abort();
    const ac = new AbortController();
    abortRef.current = ac;
    const resp = await papersApi.findRelated(body, ac.signal);
    return resp.data as RelatedPapersResponse;
  },
});

useEffect(() => {
  return () => abortRef.current?.abort();
}, []);
```

And in `client.ts`:

```ts
findRelated: (body: RelatedPapersBody, signal?: AbortSignal) =>
  api.post('/papers/related', body, { signal }),
```

Axios surfaces aborted requests as a `CanceledError` (which IS an `Error` subclass) — the `mutation.isError` path will treat it as an error. To avoid showing "Request aborted" to the user, ignore it in the mutationFn:

```tsx
try {
  const resp = await papersApi.findRelated(body, ac.signal);
  return resp.data as RelatedPapersResponse;
} catch (err) {
  if (axios.isCancel(err)) {
    // Unmount cancellation — swallow silently; React Query won't
    // call onError because the component is gone.
    throw err;  // still throw so the mutation state is `error` but
                // the error banner won't render (component unmounted)
  }
  throw err;
}
```

Add a vitest test mirroring the AskLibrary unmount test: render → click → unmount → assert the AbortSignal fired.

**Why it matters:**

R3's CRITIQUE-r3.md #11 surfaced the same gap for AskLibrary and was fixed. R4 introduces a NEW network surface and re-opens the gap. The wasted-bandwidth case is minor on a single user's flow; the user-perceived bug is the inconsistency — ExplainPanel cancels, RelatedPapersChip doesn't.

---

### 4. `getErrorMessage` returns axios "Network Error" / raw transport error to the user — fallback never fires for successful HTTP errors

**Category:** UX / Idiom
**Severity:** MEDIUM
**Reviewer:** Frontend Correctness + UX

**What your code does:**

`frontend/src/api/errors.ts:15-30`:

```ts
export function getErrorMessage(err: unknown, fallback = '...'): string {
  const detail = maybeAxios?.response?.data?.detail;
  if (typeof detail === 'string' && detail.length > 0) return detail;
  if (err instanceof Error && err.message) return err.message;  // ← always wins for axios errors
  return fallback;
}
```

For an axios error WITHOUT a parseable `response.data.detail` (e.g., 502 Bad Gateway with an HTML proxy page, or a non-JSON server error), `err.message` IS `"Request failed with status code 502"` or `"Network Error"`. That's what the user sees in the banner, not the page-specific fallback string passed by the caller.

The per-page fallback string (`'Failed to find related papers. Please try again.'`, `'Failed to get an answer. Please try again.'`, `'Failed to generate explanation. Please try again.'`) only fires when the error is:
- Not an axios error with detail, AND
- Not an `Error` instance at all (rare — `throw "string"` or a plain object).

In practice, this is almost never. The "page-specific fallback" is dead-code for ~99% of real errors.

**What production does instead:**

Two patterns:

(a) Use the fallback as a PREFIX/SUFFIX rather than a replacement when transport details are user-hostile:

```ts
export function getErrorMessage(err: unknown, fallback = '...'): string {
  const detail = maybeAxios?.response?.data?.detail;
  if (typeof detail === 'string' && detail.length > 0) return detail;
  // axios's "Request failed with status code 502" is technically true
  // but unhelpful — the page-specific fallback is the user-facing copy.
  // Only surface raw Error.message when it's NOT an axios transport error.
  const isAxios = (err as { isAxiosError?: boolean })?.isAxiosError === true;
  if (!isAxios && err instanceof Error && err.message) return err.message;
  return fallback;
}
```

(b) Or use `axios.isAxiosError(err)` (the canonical check) and surface a status-aware message:

```ts
if (axios.isAxiosError(err)) {
  if (err.response?.status === 502) return `${fallback} (server temporarily unavailable)`;
  if (err.response?.status === 429) return `${fallback} (rate limited — try again shortly)`;
  return fallback;
}
```

**Why it matters:**

The simplify pass extracted `getErrorMessage` from three call sites, but the semantics it codified were broken in all three. The reviewer who flagged this for ExplainPanel in R2 saw "Failed to generate explanation" only when the test mocked `new Error('Network error')` — in production, the user sees "Request failed with status code 502" which is harder to triage. The R4 simplify didn't change the semantics; it shared the bug.

This is medium-severity (not high) because:
- The user CAN see they need to retry — `err.message` is at least a sentence.
- The information is true.

But it IS a regression from what the per-page fallback strings were *designed* to do. The test `RelatedPapersChip.test.tsx` line 156-157 exposes it: when the error is `new Error('Network error')`, the test asserts the rendered message contains "network error" — NOT the page-specific fallback. The fallback is unused.

**The improvement:**

Adopt pattern (a): only consult `Error.message` when the error is NOT a transport-layer axios error. Add a test asserting the fallback string appears for a 502 with HTML body.

---

### 5. Bit-quantization toggle test patches `_use_bit_quantization` directly instead of `config.settings.USE_BIT_QUANTIZATION` — doesn't round-trip the wiring

**Category:** Robustness / Test quality
**Severity:** MEDIUM
**Reviewer:** Backend Correctness, Hardening Completeness

**What your code does:**

`tests/services/test_rag_service.py:629-634`:

```python
monkeypatch.setattr(
    "backend.services.rag_service._use_bit_quantization",
    lambda: True,
)
```

This replaces the `_use_bit_quantization()` function itself. The test proves "if `_use_bit_quantization()` returns True, the bit SQL runs" — but it does NOT prove the wire-up from `config.settings.USE_BIT_QUANTIZATION=True` → `_use_bit_quantization() returns True`. A separate test (`test_use_bit_quantization_reads_settings_at_call_time`) verifies the settings indirection in isolation, but the integration is never exercised by the same test that verifies the SQL.

The implementer's run notes flag this directly: "Does the bit-quantize toggle test ACTUALLY round-trip a query through the bit path or just patch settings?" — the answer is: it patches the *function*, not the setting.

**What production does instead:**

The full round-trip should go: monkeypatch `config.settings.USE_BIT_QUANTIZATION = True` → call `retrieve()` → assert the bit SQL ran. Replace the function-level patch with a settings-level patch:

```python
monkeypatch.setattr(
    "config.settings.USE_BIT_QUANTIZATION", True
)
# Don't patch _use_bit_quantization — let it read settings.
```

**Why it matters:**

The test as written passes even if someone replaces `_use_bit_quantization()` with `return False`. The integration the test claims to verify (flag-on → bit path) is not actually verified end-to-end. This is a small but classic test-mock smell: the unit-of-isolation is wider than the unit-of-behaviour, so mocking blunts the test's signal.

**The improvement:**

Change the monkeypatch target. Verify the assertion still holds. If it doesn't, the bug is real — fix it.

---

### 6. `RelatedPapersChip` popover lacks Escape / outside-click dismissal — diverges from CitationPanel pattern

**Category:** UX / Accessibility
**Severity:** MEDIUM
**Reviewer:** Frontend Correctness + UX

**What your code does:**

The popover (`RelatedPapersChip.tsx:82-169`) opens via the toggle button. The ONLY dismissal path is clicking the toggle button a second time. No Escape-key listener. No outside-click handler. No focus management when the popover opens — focus stays on the trigger.

Contrast with CitationPanel (`frontend/src/components/CitationPanel.tsx:25-54`) which is the established pattern in this codebase: Escape closes it, outside-click closes it, focus moves to the close button on mount.

The popover wrapping `div` is missing `role="dialog"` (or `role="region"`). It does have a `data-testid` but no `aria-label`. The trigger has `aria-expanded` (good), but no `aria-controls` pointing at the popover's id, so a screen reader doesn't know which region the expand controls.

**What production does instead:**

The WAI-ARIA APG non-modal disclosure pattern:
- Trigger: `aria-expanded`, `aria-controls="related-papers-popover-{cardId}"`.
- Popover: `id="related-papers-popover-{cardId}"`, `role="region"` (or `role="group"`), `aria-label="Related papers"`.
- Escape: closes the popover, returns focus to the trigger.
- Outside-click: closes (consistent with CitationPanel).
- Focus on open: NOT required for a non-modal disclosure (the user clicked the trigger; tab order takes them into the popover if they want).

Code sketch:

```tsx
const popoverRef = useRef<HTMLDivElement | null>(null);
const popoverId = `related-papers-popover-${useId()}`;

useEffect(() => {
  if (!open) return;
  const onKey = (e: KeyboardEvent) => {
    if (e.key === 'Escape') setOpen(false);
  };
  const onClick = (e: MouseEvent) => {
    const node = popoverRef.current;
    if (!node) return;
    if (e.target instanceof Node && !node.contains(e.target)) {
      // Don't close on click of the trigger itself — let the toggle handler run.
      // (Trigger click would re-open; cleaner to scope outside-click to non-trigger.)
      setOpen(false);
    }
  };
  document.addEventListener('keydown', onKey);
  document.addEventListener('mousedown', onClick);
  return () => {
    document.removeEventListener('keydown', onKey);
    document.removeEventListener('mousedown', onClick);
  };
}, [open]);
```

**Why it matters:**

A user on `/review` with the popover open expects Escape to close it (every other modal in the app honours Escape — CitationPanel via the inherited pattern). The inconsistency is a usability bug. From an accessibility lens, the missing `aria-controls` means JAWS/NVDA users hear "expanded button" but don't get directed to the popover.

R3 explicitly extracted CitationPanel to share this pattern across ExplainPanel + AskLibraryPage; R4 added a third disclosure surface and didn't pick up the pattern.

**The improvement:**

Apply the dismissal pattern above. Add tests:
- `it('closes on Escape')` — render, click toggle, press Escape, assert popover gone.
- `it('closes on outside click')` — render, click toggle, click body, assert gone.
- `it('exposes aria-controls')` — assert the trigger's `aria-controls` matches the popover's `id`.

---

### 7. `RelatedPapersChip` doesn't re-fetch when card content changes — `mutation.isIdle` gate is too strict

**Category:** UX / Correctness
**Severity:** MEDIUM
**Reviewer:** Frontend Correctness + UX

**What your code does:**

`RelatedPapersChip.tsx:49-60`:

```tsx
const handleToggle = useCallback(() => {
  const next = !open;
  setOpen(next);
  if (next && mutation.isIdle) {  // ← only on first open ever
    mutation.mutate({ query: queryText, top_k: TOP_K_RELATED_PAPERS });
  }
}, [open, mutation, queryText]);
```

The component is keyed on `cardId` (via parent), but the QUERY text is `cardFront + cardBack`. If the user opens Find Related, sees the result, edits the card (changing front/back), the props `cardFront`/`cardBack` change but the popover state is stale:
- Collapsing and reopening shows the OLD results because `mutation.isIdle` is false (it's `success` after the first call).
- The user has to know to click `Try again` (which only appears in the error state — `RelatedPapersChip.tsx:106-112`).

Worse: there's NO `Try again` button in the success state. The result is frozen for the card's lifetime in this component.

**What production does instead:**

Either:
- Add a "Refresh" button next to the close in the success state.
- Reset the mutation when `queryText` changes:

```tsx
const lastQueryRef = useRef(queryText);
useEffect(() => {
  if (queryText !== lastQueryRef.current) {
    lastQueryRef.current = queryText;
    mutation.reset();  // back to idle; next open re-fetches
  }
}, [queryText]);
```

The implementer comment acknowledges this gap: "If the card text changed the user can click Retry" — but Retry only exists in the error state.

**Why it matters:**

Medium severity because:
- It's surfaced from a card-edit flow that not every user takes.
- The user CAN close and reopen the card to force unmount/remount (the `<RelatedPapersChip>` is keyed on card.id; switching cards re-mounts).

But for a user editing the same card, the related-papers signal is silently stale. That's a UX regression vs ExplainPanel, which threads the queryText into its retry handlers.

**The improvement:**

Either add the explicit Refresh button or wire the `useEffect` reset. Test that editing the card causes a re-fetch on next open.

---

### 8. `embedding_timeout` test asserts `timeout.read` but EmbeddingInterface uses `httpx.Timeout(N, connect=C)` — confusion between read/write/pool dimensions

**Category:** Test correctness / Idiom
**Severity:** MEDIUM
**Reviewer:** Backend Correctness

**What your code does:**

`tests/test_embedding_interface.py:68-77`:

```python
timeout = captured_kwargs["timeout"]
assert isinstance(timeout, httpx.Timeout)
# httpx.Timeout's repr exposes per-component values; we read them
# via attribute access. The four-pool model means `read` is the
# request-timeout dimension when `httpx.Timeout(N, connect=C)` is
# the constructor form used by `EmbeddingInterface`.
assert timeout.read == EMBEDDING_REQUEST_TIMEOUT_SECONDS
assert timeout.connect == EMBEDDING_CONNECT_TIMEOUT_SECONDS
```

The test is correct that `httpx.Timeout(N, connect=C)` sets `read=write=pool=N` and `connect=C`. But the test ONLY verifies `read` and `connect`. It does NOT verify `write` and `pool` — which production embedding requests also use (write for the request body upload, pool for connection pool acquisition).

If a future settings change splits these (e.g., `EMBEDDING_WRITE_TIMEOUT_SECONDS`), only the `read` dimension would be policed by this test. The test claims "exact `httpx.Timeout` values" but only checks 2 of 4.

**What production does instead:**

Either:
- Assert all four dimensions match the same `EMBEDDING_REQUEST_TIMEOUT_SECONDS` (current behaviour):

```python
assert timeout.connect == EMBEDDING_CONNECT_TIMEOUT_SECONDS
for dim in ("read", "write", "pool"):
    assert getattr(timeout, dim) == EMBEDDING_REQUEST_TIMEOUT_SECONDS, (
        f"timeout.{dim} drifted from request-timeout"
    )
```

- Or assert the timeout equals an explicit construct:

```python
expected = httpx.Timeout(
    EMBEDDING_REQUEST_TIMEOUT_SECONDS,
    connect=EMBEDDING_CONNECT_TIMEOUT_SECONDS,
)
assert timeout == expected
# httpx.Timeout has __eq__ on (connect, read, write, pool).
```

The second form is the canonical idiom — one assert, all dimensions.

**Why it matters:**

This is the kind of "test claims more than it tests" issue Cycle 1 reviews are designed to catch. The R4 acceptance criterion was "test asserts captured `timeout` has the exact `EMBEDDING_REQUEST_TIMEOUT_SECONDS` and `EMBEDDING_CONNECT_TIMEOUT_SECONDS` values" — strictly, the test does. But "exact" usually implies "all dimensions of the Timeout object," not "two of four."

**The improvement:**

Use `httpx.Timeout` `__eq__` to compare the whole envelope, OR assert all four dimensions explicitly.

---

### 9. Route ordering invariant test asserts 200, but a regression could pass it via int-parse failure path

**Category:** Test brittleness / API design
**Severity:** LOW
**Reviewer:** API Design + Invariants

**What your code does:**

`tests/api/test_papers.py:550-570`:

```python
def test_related_does_not_shadow_paper_detail_route(client, monkeypatch):
    _patch_related_embed(monkeypatch)
    resp = client.post(
        "/api/v1/papers/related",
        json={"query": "anything"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"items": []}
```

The test relies on the empty-corpus case returning `200 {"items": []}`. That's a positive signal, but it conflates two reasons the response could be 200:
1. The `/related` route was reached (the intended invariant).
2. Some other route returned 200 with `{"items": []}` — unlikely, but possible if a future refactor changes the dispatcher.

A stronger invariant test would assert the SPECIFIC route was reached, e.g., by spying on `rag_service.find_related_papers` being called. With the current test, a regression that routes `/related` to `GET /{paper_id}` would NOT 500 (because it's a POST, not GET) — it would 405 Method Not Allowed. That's testable, but the current test asserts only the happy outcome, not the dispatch.

Also: the docstring claims "A cross-method check (e.g. GET /related → 422) is unreliable here because FastAPI's `GET /{paper_id}` happily attempts to parse 'related' as int and returns 422" — this is correct, but it means the route ordering is fragile precisely BECAUSE FastAPI doesn't 405. The test does prove the POST is dispatched correctly; it just doesn't prove the cross-method shadow is impossible (which IS impossible at the framework level — a different test won't help).

**What production does instead:**

The test is fine. The fragility is acknowledged in the docstring. The improvement is minor: add an assertion that `rag_service.find_related_papers` was invoked:

```python
def test_related_does_not_shadow_paper_detail_route(client, monkeypatch):
    spy = MagicMock(return_value=[])
    monkeypatch.setattr("backend.services.rag_service.find_related_papers", spy)
    # ... (no need for _patch_related_embed; spy short-circuits embed)
    resp = client.post("/api/v1/papers/related", json={"query": "anything"})
    assert resp.status_code == 200
    assert spy.called, "find_related_papers was not invoked — route dispatch went elsewhere"
```

**Why it matters:**

Low severity — the test as written would catch a real regression (route ordering bug → POST returns 405 or a non-`{items: []}` shape). The current form is just slightly less specific than it could be.

**The improvement:**

Add a spy on `find_related_papers` to make the dispatch explicit. Keeps the test self-documenting.

---

### 10. `init_db` env-var test uses `importlib.reload` — fragile global module reset

**Category:** Robustness / Test isolation
**Severity:** LOW
**Reviewer:** Backend Correctness

**What your code does:**

`tests/test_rag_schema.py:585-635`:

```python
monkeypatch.setenv("USE_BIT_QUANTIZATION", "true")
monkeypatch.setenv("FLASHCARD_DATA_DIR", str(tmp_path))
from config import settings as _settings_mod
importlib.reload(_settings_mod)
from backend.db import database as _db_mod
importlib.reload(_db_mod)
_db_mod.init_db()
# ... assertions ...
# Reset the env + module state so subsequent tests see the default.
monkeypatch.delenv("USE_BIT_QUANTIZATION", raising=False)
importlib.reload(_settings_mod)
importlib.reload(_db_mod)
```

`importlib.reload` is a sledgehammer. It re-runs the module body, but other modules that imported names FROM these modules (e.g., `from config.settings import USE_BIT_QUANTIZATION`) still hold the ORIGINAL value. If a future test imports `rag_service` (which imports `_settings` indirectly), it could see stale values.

The cleanup-after-test is hand-written rather than relying on pytest fixtures, which means if an assertion fails mid-test, the reload-back is skipped and downstream tests are polluted.

**What production does instead:**

Pytest fixtures with `monkeypatch` and a cleanup yield:

```python
@pytest.fixture
def with_bit_quantization_flag(monkeypatch, tmp_path):
    monkeypatch.setenv("USE_BIT_QUANTIZATION", "true")
    monkeypatch.setenv("FLASHCARD_DATA_DIR", str(tmp_path))
    import importlib
    from config import settings as _settings_mod
    importlib.reload(_settings_mod)
    from backend.db import database as _db_mod
    importlib.reload(_db_mod)
    yield _db_mod
    # Pytest's monkeypatch unsets the env vars automatically.
    importlib.reload(_settings_mod)
    importlib.reload(_db_mod)
```

Or better: refactor `init_db` to read `USE_BIT_QUANTIZATION` at call-time (mirroring the `_use_bit_quantization()` indirection in `rag_service.py`), so the test can monkeypatch `config.settings.USE_BIT_QUANTIZATION` without reload:

```python
# backend/db/database.py
def init_db() -> None:
    from config.settings import USE_BIT_QUANTIZATION as _flag
    # ... use _flag ...
```

That removes the reload entirely.

**Why it matters:**

Low — the tests do pass, and the reload is bounded to two tests. But it's a class of test that occasionally flakes when test ordering changes, and the hand-written cleanup is fragile.

**The improvement:**

Refactor `init_db` to read the flag at call-time, then drop the reloads. Or wrap the boilerplate in a fixture.

---

### 11. `RelatedPapersChip` snippet rendering doesn't escape — XSS surface if backend ever returns chunk text from a hostile PDF

**Category:** Security / Robustness
**Severity:** LOW (in v1) / MEDIUM (in v1.5)
**Reviewer:** Frontend Correctness + UX, Hardening Completeness

**What your code does:**

`RelatedPapersChip.tsx:159-163`:

```tsx
{item.snippet && (
  <p className="related-papers-chip__snippet">
    {item.snippet}
  </p>
)}
```

React's JSX text interpolation IS XSS-safe (it escapes HTML entities). So the snippet itself is safe.

BUT — the snippet comes from `backend/services/rag_service.py:_truncate_snippet(text)` which takes `c.text` from the `chunks` table. `chunks.text` was extracted from a PDF via pdfminer or pypdf. A hostile PDF could embed HTML, scripts, or even rendered Unicode that mimics URLs. The chunk text is shown as `<p>{item.snippet}</p>` — safe today.

The risk is the v1.5 enhancement to render the snippet as Markdown / with embedded links: the moment someone reaches for `<div dangerouslySetInnerHTML={{__html: item.snippet}}>` or a Markdown renderer that auto-links, the XSS surface opens.

Adjacent concern: `item.title` comes from `papers.title` which can be user-edited (the metadata-only POST `/papers` endpoint). Today it's rendered as `<Link to={...}>{item.title}</Link>` — also React-safe — but as a Link `to` prop value, the URL `/library/${item.paper_id}` interpolation is safe because `paper_id` is a number.

**What production does instead:**

Document the assumption: "Snippet/title are treated as plain text. If you add Markdown rendering, sanitize via DOMPurify or rehype-sanitize first." Add a code comment at the snippet rendering site flagging this.

**Why it matters:**

Low today (React saves you). Medium in v1.5 if anyone adds Markdown rendering. The R4 hardening pass was an opportunity to land a defensive comment / lint rule pinning this.

**The improvement:**

Add a code comment:

```tsx
{/* Snippet is chunk text from the source PDF. React's JSX interpolation
    escapes HTML — DO NOT switch to dangerouslySetInnerHTML or a
    Markdown renderer without first sanitizing (DOMPurify). */}
{item.snippet && <p className="related-papers-chip__snippet">{item.snippet}</p>}
```

Same comment near `item.title`.

---

### 12. `find_related_papers` SQL doesn't apply `LIMIT :knn_k` — relies on `ce.k = :knn_k` MATCH parameter alone

**Category:** Correctness / Robustness
**Severity:** LOW
**Reviewer:** Backend Correctness

**What your code does:**

`rag_service.py:884-910`:

```python
rows = db.execute(
    sql_text(
        """
        SELECT
            ce.chunk_id,
            ce.distance,
            c.paper_id, ...
        FROM chunk_embeddings ce
        JOIN chunks c ON c.id = ce.chunk_id
        JOIN papers p ON p.id = c.paper_id
        WHERE ce.embedding MATCH :qvec AND ce.k = :knn_k
          AND c.user_id = :user_id
          AND c.embedding_status = 'ready'
        ORDER BY ce.distance
        """
    ),
    {"qvec": query_bytes, "knn_k": knn_k, "user_id": user_id},
).all()
```

No `LIMIT` clause. The `ce.k = :knn_k` parameter caps vec0's KNN scan, but if the JOIN-side filters (`user_id`, `embedding_status='ready'`) prune nothing, sqlite-vec returns up to `knn_k` rows. The aggregation in Python is bounded by `knn_k`, which is at most 400 today (or 600 if Finding #2 is applied).

Contrast with `_retrieve_float32` which explicitly applies `LIMIT :top_k`:

```sql
WHERE ce.embedding MATCH :qvec AND ce.k = :knn_k ...
LIMIT :top_k
```

The asymmetry is intentional — `find_related_papers` wants all the chunks for aggregation, not just top_k. But absent a LIMIT, a future query that drops the user_id filter (e.g., admin tooling) could OOM on a corpus with hundreds of thousands of chunks.

**What production does instead:**

Add a defensive `LIMIT :knn_k` to the SQL:

```sql
ORDER BY ce.distance
LIMIT :knn_k
```

It's a no-op for correctness (vec0 already caps at knn_k via `ce.k`), but it documents intent and protects against a future SQL refactor that drops the `ce.k` predicate.

**Why it matters:**

Low — the bug doesn't manifest today. The improvement is documentary.

**The improvement:**

Add the LIMIT clause and a comment ("belt-and-suspenders bound; vec0's `k` parameter caps the scan, this caps the result set").

---

## Summary

| #  | Finding                                                                                          | Category                  | Severity      | Reviewer(s)                                  |
|----|--------------------------------------------------------------------------------------------------|---------------------------|---------------|----------------------------------------------|
| 1  | Bit-quantization populate gap — silent zero results on flag flip                                 | Robustness / Correctness  | CRITICAL      | Backend, Hardening                           |
| 2  | `find_related_papers` knn_k cap silently degrades 30× multiplier to 20× at top_k=20              | Correctness / Performance | HIGH          | Backend                                      |
| 3  | `RelatedPapersChip` mutation has no AbortSignal — leaks on unmount                               | Robustness                | HIGH          | Frontend                                     |
| 4  | `getErrorMessage` per-page fallback rarely fires; axios `err.message` always wins                | UX / Idiom                | MEDIUM        | Frontend                                     |
| 5  | Bit-toggle test patches `_use_bit_quantization` instead of settings — doesn't round-trip wiring  | Robustness / Test quality | MEDIUM        | Backend, Hardening                           |
| 6  | `RelatedPapersChip` popover lacks Escape/outside-click — diverges from CitationPanel pattern     | UX / Accessibility        | MEDIUM        | Frontend                                     |
| 7  | `RelatedPapersChip` doesn't re-fetch on card-content change — stale results after edit           | UX / Correctness          | MEDIUM        | Frontend                                     |
| 8  | Embedding-timeout test checks only `read`/`connect` (2 of 4 dimensions)                          | Test correctness          | MEDIUM        | Backend                                      |
| 9  | Route-ordering test asserts 200 but doesn't spy on dispatch — could pass on coincidence          | API Design / Test         | LOW           | API Design                                   |
| 10 | `init_db` bit-flag test uses `importlib.reload` — fragile global module reset                    | Robustness / Test         | LOW           | Backend                                      |
| 11 | `RelatedPapersChip` snippet/title XSS surface in v1.5 if Markdown is added — needs code comment  | Security / Robustness     | LOW (today)   | Frontend, Hardening                          |
| 12 | `find_related_papers` SQL lacks explicit `LIMIT :knn_k` — documentary, not functional today      | Correctness / Robustness  | LOW           | Backend                                      |

## Top one-line finding

**#1 Bit-quantization populate gap**: `_retrieve_bit_quantized` reads from `chunk_embeddings_bit` but `paper_service` only writes to `chunk_embeddings` — flipping `USE_BIT_QUANTIZATION=true` on an existing corpus silently returns zero search results with no error or log signal.
