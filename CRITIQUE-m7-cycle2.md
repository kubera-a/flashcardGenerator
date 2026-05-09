# Critique: M7 Cycle 2 (post-fix review)

Scope: diff `1326bb4..HEAD` is empty (Cycle 1 fixes are the latest commit). So this is a review of the cumulative `17891b9..HEAD` after Cycle 1 fixes landed. Focus per the user's brief: "Look for issues the first pass missed AND issues introduced by the fixes — particularly type errors that vitest wouldn't catch."

## Verification baseline

| Check | Result |
|---|---|
| `npm --prefix frontend run lint` | exit 0 |
| `npm --prefix frontend run build` | exit 0 |
| `npm --prefix frontend run test:run` | 9 files, 44 tests, all pass |

---

## Findings

### 1. Cycle 1 introduced a regression: `RouteAwareBoundary` with `key={location.pathname}` forces `<Routes>` and the active route element to unmount on every URL change

**Category:** Robustness / regression
**Severity:** medium
**Source:** Cycle 1 fix (Finding #8 from CRITIQUE-m7.md)

**What the code does:**

`frontend/src/App.tsx:28-31`:

```tsx
function RouteAwareBoundary({ children }: { children: React.ReactNode }) {
  const location = useLocation();
  return <ErrorBoundary key={location.pathname}>{children}</ErrorBoundary>;
}
```

`<RouteAwareBoundary>` wraps `<Routes>` (lines 47-54). The `key={location.pathname}` causes the boundary to remount on every URL change, which unmounts `<Routes>` and the matched route element.

**The regression:**

Before Cycle 1, navigating `/review/1` → `/review/2` kept `<ReviewPage>` mounted with the same component instance, just with updated `useParams()`. Now that path:

1. `RouteAwareBoundary` key changes (`/review/1` → `/review/2`).
2. The boundary unmounts → `<Routes>` unmounts → `<ReviewPage>` instance unmounts entirely.
3. The boundary remounts → new `<Routes>` matches → fresh `<ReviewPage>` instance mounts.

That kills:
- The local `filter` state in `ReviewPage` (lines 28-29) — user's filter selection resets between sessions.
- The local `flash` banner state — any pending success/error message is wiped.
- The `<CardEditor>` per-card draft state — unsaved drafts in any expanded editor are lost.
- React-query in-flight queries scoped to the just-unmounted instance.

For navigation between *different* routes (`/review/1` → `/upload`) this is unchanged from previous behavior because `<Routes>` would unmount the previous element anyway. The regression specifically affects navigation between two URLs that match the same route (`/review/:sessionId`).

**Why it matters:**

The user reported that M7's goal is "consistent error handling … without regressing behavior." This is a behavior regression introduced by the fix. It's quietly wrong: tests still pass (no test exercises navigation between two `/review/:id` paths), build is clean, but production users will experience filter-reset and draft-loss on every session switch.

**The fix:**

Move the boundary inside each `<Route>`'s element so it lives within the route's lifecycle, not the wrapper's:

```tsx
// App.tsx
function Layout() {
  return (
    <div className="app-container">
      <nav className="navbar">{/* ... */}</nav>
      <main className="main-content">
        <Routes>
          <Route path="/" element={<ErrorBoundary><HomePage /></ErrorBoundary>} />
          <Route path="/upload" element={<ErrorBoundary><UploadPage /></ErrorBoundary>} />
          <Route path="/review/:sessionId" element={<ErrorBoundary><ReviewPage /></ErrorBoundary>} />
          <Route path="/prompts" element={<ErrorBoundary><PromptsPage /></ErrorBoundary>} />
        </Routes>
      </main>
    </div>
  );
}
```

Behavior:
- `/review/1` → `/review/2`: same `<Route>` matched, same element (`<ErrorBoundary><ReviewPage/></ErrorBoundary>`) — React reconciles. `<ErrorBoundary>` instance is preserved, and its `error` state is preserved. `<ReviewPage>` re-renders with new params. **State is preserved.**
- `/review/1` → `/upload`: different `<Route>` matched, React Router unmounts the `/review/:id` element → unmounts the boundary → unmounts ReviewPage. Mounts the new boundary + UploadPage. **Boundary state for the previous route is correctly cleared.**
- Render error in `/review/1`: that route's boundary catches it. User can navigate to `/upload` → that route's boundary unmounts the broken one. User returns to `/review/1` → fresh boundary instance, fresh ReviewPage.

This is the cleanest pattern and removes the regression entirely. The `RouteAwareBoundary` wrapper can go.

---

### 2. CardEditor's "previous prop tracker" pattern works but the comparison key is fragile

**Category:** Idiom / robustness
**Severity:** low
**Source:** Cycle 1 fix (Finding #6 from CRITIQUE-m7.md)

**What the code does:**

`frontend/src/pages/review/CardEditor.tsx:55-61`:

```tsx
const [prevCardKey, setPrevCardKey] = useState(`${card.front}\0${card.back}`);
const currentCardKey = `${card.front}\0${card.back}`;
if (mode === 'view' && prevCardKey !== currentCardKey) {
  setPrevCardKey(currentCardKey);
  setEditFront(card.front);
  setEditBack(card.back);
}
```

The `\0` (NUL) separator is used because the card front/back are arbitrary user text and we need a delimiter that can't appear in valid content. NUL is a reasonable choice — it can technically appear in JS strings but realistically won't survive an LLM round-trip.

**Why it matters:**

If a card *did* contain a NUL (e.g., from a future feature that allows binary blobs in cards, or from a malformed LLM response), the comparison would falsely report no-change for two distinct (front, back) tuples and the re-sync wouldn't fire. Extremely unlikely in practice but not bulletproof.

A safer alternative: include `card.id` in the key (already-stable per-card) and use a less-magical separator:

```tsx
const currentCardKey = JSON.stringify([card.id, card.front, card.back]);
```

`JSON.stringify` is unambiguous and the `card.id` makes the key collision-proof across cards (though `key={card.id}` on `<CardEditor>` already guarantees we only ever compare same-id keys, so the id inclusion is belt-and-braces).

**Don't apply this fix.** It's a defensive nit on an already-correct implementation. Flag it for awareness; the current code is fine.

---

### 3. `RejectionType` cast loses type safety in CardEditor's `<select>`

**Category:** TypeScript correctness
**Severity:** low
**Source:** Pre-existing (Cycle 1 didn't touch this), but missed by Cycle 1 review

**What the code does:**

`frontend/src/pages/review/CardEditor.tsx:117`:

```tsx
<select value={rejectType} onChange={(e) => setRejectType(e.target.value as RejectionType)}>
  <option value="unclear">Unclear question</option>
  <option value="incorrect">Incorrect information</option>
  ...
```

The `as RejectionType` cast assumes the `<option>` values match the type's union literals. They do today, but if someone adds an `<option value="typo">` without updating the `RejectionType` definition, TypeScript silently allows it — runtime sends `'typo'` to the backend, which returns 422.

**Why it matters:**

This is the standard React `<select>` typing trap. The `as` cast is a type assertion, not a check. The fix is a type guard, but it's not really worth the ceremony for a 5-option enum. Flag and defer.

**The fix (defer):**

```tsx
const REJECTION_TYPES: ReadonlyArray<RejectionType> = ['unclear', 'incorrect', 'too_complex', 'duplicate', 'other'];

function isRejectionType(value: string): value is RejectionType {
  return (REJECTION_TYPES as ReadonlyArray<string>).includes(value);
}

// ...
onChange={(e) => {
  const v = e.target.value;
  if (isRejectionType(v)) setRejectType(v);
}}
```

Or hoist the options array and `.map()` over it so the source of truth lives in one place.

---

### 4. `FlashMessage` state is reinvented in two pages — extract a `useFlash` hook

**Category:** Idiom / DRY
**Severity:** low
**Source:** Pre-existing, missed by Cycle 1 (the `ErrorBanner` finding was about presentation, not state management)

**What the code does:**

`ReviewPage.tsx:16-33` and `PromptsPage.tsx:127, 157, 159, 167` both reimplement:

```tsx
const [flash, setFlash] = useState<{ text: string; variant: BannerVariant } | null>(null);
const showError = (text: string) => setFlash({ text, variant: 'error' });
const showSuccess = (text: string) => setFlash({ text, variant: 'success' });
const showInfo = (text: string) => setFlash({ text, variant: 'info' });
```

PromptsPage inlines `setFlash` directly in mutations rather than wrapping in helpers, but the underlying state shape is identical. Both pages render `<ErrorBanner message={flash.text} variant={flash.variant} onDismiss={() => setFlash(null)} />`.

**Why it matters:**

Forward-looking: any new page that needs flash messages will reinvent this *again*. The third copy is when the abstraction earns its keep, and we're at copy two. Also, the lack of auto-dismiss (a typical toast UX) means errors persist until the user clicks the X — a `useFlash` hook could centralize that.

**The fix (defer):**

```tsx
// frontend/src/components/useFlash.ts
import { useCallback, useState } from 'react';
import type { BannerVariant } from './ErrorBanner';

export interface FlashState {
  text: string;
  variant: BannerVariant;
}

export function useFlash() {
  const [flash, setFlash] = useState<FlashState | null>(null);
  const showError = useCallback((text: string) => setFlash({ text, variant: 'error' }), []);
  const showSuccess = useCallback((text: string) => setFlash({ text, variant: 'success' }), []);
  const showInfo = useCallback((text: string) => setFlash({ text, variant: 'info' }), []);
  const dismiss = useCallback(() => setFlash(null), []);
  return { flash, showError, showSuccess, showInfo, dismiss };
}
```

Then both pages collapse to:

```tsx
const { flash, showError, showSuccess, showInfo, dismiss } = useFlash();
// ...
{flash && <ErrorBanner message={flash.text} variant={flash.variant} onDismiss={dismiss} />}
```

Defer to the next polish pass; not introduced by Cycle 1.

---

### 5. CardList test "renders one CardEditor block per card" doesn't actually verify `key` correctness

**Category:** Test sufficiency
**Severity:** low
**Source:** Cycle 1 test addition (Finding #11)

**What the code does:**

`CardList.test.tsx:38-59`:

```tsx
it('renders one CardEditor block per card (asserted via per-card status indicators)', () => {
  const cards = [
    makeCard({ id: 1, front: 'card-one' }),
    makeCard({ id: 2, front: 'card-two' }),
    makeCard({ id: 3, front: 'card-three' }),
  ];
  // ...
  expect(screen.getByText(/card-one/)).toBeInTheDocument();
  // ...
});
```

This asserts that the *text* of each card appears, but doesn't assert the rendered count. If `CardList` accidentally rendered the same card three times (some bug in the `.map`), this test would still pass because each text appears at least once.

**Why it matters:**

It's a coverage gap, not a bug. The intent comment says "one CardEditor block per card" but the test doesn't verify that.

**The fix (small, low priority):**

```tsx
// Assert exactly one CardEditor (.card-item) per card.
expect(document.querySelectorAll('.card-item')).toHaveLength(3);
```

Or use a per-card test ID. Don't apply now — strictly a test-quality nit, not a regression.

---

### 6. `ErrorBoundary` `componentStack` is logged but lost — no test for it

**Category:** Test sufficiency / observability
**Severity:** low
**Source:** Pre-existing, missed by Cycle 1

**What the code does:**

`ErrorBoundary.tsx:24-28`:

```tsx
componentDidCatch(error: Error, info: ErrorInfo): void {
  console.error('ErrorBoundary caught:', error, info.componentStack);
}
```

The new tests in `ErrorBoundary.test.tsx` assert the fallback markup but suppress console.error, so they don't verify the boundary actually *calls* `componentDidCatch` with the right info. If a future refactor accidentally removed the `console.error` (e.g., "let's wire to a logger" → import fails → silent regression), the tests would still pass.

**Why it matters:**

In production, this `console.error` is the only signal that the boundary fired. Pinning it via test guards the observability surface.

**The fix (small, low priority):**

```tsx
it('calls componentDidCatch and logs to console.error', () => {
  const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
  render(
    <ErrorBoundary>
      <Boom shouldThrow />
    </ErrorBoundary>,
  );
  expect(errSpy).toHaveBeenCalledWith(
    expect.stringContaining('ErrorBoundary caught:'),
    expect.any(Error),
    expect.any(String),
  );
  errSpy.mockRestore();
});
```

Don't apply unless test count is low. Defer.

---

### 7. `aria-atomic` is missing from the info-variant test (test inconsistency, not source bug)

**Category:** Test consistency
**Severity:** low
**Source:** Cycle 1 test addition (Finding #3)

**What the code does:**

`ErrorBanner.test.tsx:30-35` (info variant) asserts `role` and `aria-live` but not `aria-atomic`, while the error and success tests assert all three. The source code applies `aria-atomic="true"` to all variants, so the info test is incomplete relative to the others.

**Why it matters:**

Trivial test consistency issue. Not a bug; if the source removed `aria-atomic`, the error and success tests would catch it.

**The fix (one line):**

Add `expect(banner).toHaveAttribute('aria-atomic', 'true');` to the info-variant test. Don't bother — coverage is duplicate.

---

## Summary

| # | Finding | Severity | Cycle 2 action |
|---|---|---|---|
| 1 | `RouteAwareBoundary` causes route unmount on same-route nav change (regression introduced by Cycle 1) | medium | **Apply** — move boundary inside per-route elements |
| 2 | CardEditor `prevCardKey` uses `\0` separator | low | Defer (theoretical, not actionable) |
| 3 | `RejectionType` cast loses type safety | low | Defer |
| 4 | `FlashMessage` state duplicated across pages | low | Defer (forward-looking) |
| 5 | CardList test doesn't verify exact card count | low | Defer (test-quality nit) |
| 6 | `componentDidCatch` console.error untested | low | Defer (observability nit) |
| 7 | `aria-atomic` test missing on info variant | low | Defer (consistency nit) |

**Counts:** 0 critical / 0 high / **1 medium (regression)** / 6 low.

**Cycle 2 plan:** Apply Finding #1 only (the regression). Defer the rest — they're either pre-existing issues outside M7's scope or low-value nits.

The Cycle 1 fixes did NOT introduce any type errors that vitest missed (build is clean). The one regression introduced (Finding #1) is a behavioral one — same-route param-change navigation now triggers an unmount cascade. This is exactly the class of issue the double-cycle is meant to catch.
