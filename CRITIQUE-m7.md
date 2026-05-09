# Critique: Milestone 7 (frontend polish)

Scope: diff `17891b9..HEAD` for files under `frontend/`. Multi-lens review across (a) component decomposition correctness, (b) error-handling robustness, (c) React 19 + TypeScript correctness, (d) test sufficiency.

## Verification baseline (run as part of this review)

| Check | Result |
|---|---|
| `npm --prefix frontend run lint` | exit 0, zero warnings |
| `npm --prefix frontend run build` | exit 0, 151 modules, 335.97 kB |
| `npm --prefix frontend test:run` | 4 files, 22 tests, all pass |
| Page line counts | UploadPage 305, ReviewPage 260, PromptsPage 261, HomePage 242 — all under M7's 350-line cap |
| `grep -rn "alert(" frontend/src/` | zero hits — ad-hoc alerts confirmed gone |

So the M7 acceptance criteria from `ROADMAP.md` (350-line cap, ErrorBoundary present, consistent error display, M6 tests still green) are met. The findings below are quality-of-implementation issues *within* an acceptable milestone.

---

## Findings

### 1. Legacy `error-message` div lives in two preview-step components (mismatch with implementer's note)

**Category:** Architecture / consistency
**Reviewer:** decomposition + error-handling
**Severity:** medium

**What the code does:**

The implementer's M7 report flagged "`UploadPage.tsx` keeps a legacy `error-message` div alongside `<ErrorBanner>` because M6 tests bind to it." That description is inaccurate in two ways:

1. **`UploadPage.tsx` itself uses `ErrorBanner` exclusively** (`UploadPage.tsx:300-302`). No `error-message` div there.
2. **The two extracted children re-introduce `error-message` divs:**
   - `frontend/src/pages/upload/PdfPreviewStep.tsx:116-120` — `<div className="error-message">Error starting generation: {String(errorMessage)}</div>`
   - `frontend/src/pages/upload/MarkdownPreviewStep.tsx:70-74` — same pattern
3. The UploadPage test suite (`frontend/src/pages/__tests__/UploadPage.test.tsx`) does **not** bind to `error-message` anywhere — `grep -n "error-message"` returns zero matches in that file. The test in question (line 145) uses `findByText(/error uploading file/i)`, which targets the `ErrorBanner` rendered by `UploadPage` itself, not the step components. So the rationale ("M6 tests bind to it") is not load-bearing.

**Why it matters:**

The whole point of M7's error-handling unification was "one consistent pattern." Having two preview-step components rendering raw `<div class="error-message">` while the rest of the codebase uses `<ErrorBanner role="alert">` means:

- Screen readers don't get the `role="alert"` announcement on those two error states.
- Style drift — `App.css:424` still styles `.error-message` separately from `.error-banner--error`, so the visual treatment is inconsistent (one is a flat block, the other has dismiss-button + variant colors).
- A future refactor that *removes* the `.error-message` CSS rule will silently break these two screens.

**The improvement:**

Replace both raw divs with `<ErrorBanner>`:

```tsx
// PdfPreviewStep.tsx and MarkdownPreviewStep.tsx
{isError && (
  <ErrorBanner
    message={`Error starting generation: ${String(errorMessage)}`}
    variant="error"
  />
)}
```

Then verify: `grep -rn "error-message" frontend/src/` should return only the CSS rule (or, ideally, drop the rule too once nothing depends on it).

---

### 2. `ErrorBoundary` "Reload page" recovery is heavy-handed and untested

**Category:** Robustness / UX
**Reviewer:** error-handling
**Severity:** medium

**What the code does:**

`frontend/src/components/ErrorBoundary.tsx:44-53` — the default fallback button does:

```tsx
onClick={() => {
  this.reset();
  window.location.reload();
}}
```

`reset()` clears the boundary's `error` state, then `window.location.reload()` blows away the entire document and re-runs main.tsx. The `reset()` is dead code in the default path — by the time the reload happens, the in-memory state is gone anyway.

**Why it matters:**

1. **A full reload destroys app state that the user might want preserved** — react-query cache, in-flight uploads, edit-form drafts. A render-time error in one page (e.g., a malformed `card.front` triggering a regex panic in `renderWithImages`) shouldn't punt the user to the home page and lose their place. React Router 6's data-router pattern uses `errorElement` precisely so a route can recover without nuking the whole tree; this app uses declarative `<Routes>`, so the equivalent is "render boundary fallback that calls `reset()` only" and let React re-render the children.
2. **The fallback is untested** — there's no test that throws a child and asserts the fallback markup. So the next refactor that breaks the contract (e.g., changing `error.message` to a non-string value) ships silently.

**The improvement:**

Offer two recovery paths, default to the soft one:

```tsx
return (
  <div role="alert" className="error-boundary-fallback">
    <h2>Something went wrong</h2>
    <p className="error-boundary-fallback__message">{error.message}</p>
    <button type="button" className="btn btn-primary" onClick={this.reset}>
      Try again
    </button>
    <button
      type="button"
      className="btn btn-secondary"
      onClick={() => window.location.reload()}
    >
      Reload page
    </button>
  </div>
);
```

`reset()` alone re-mounts `props.children` and lets the user retry without losing the rest of their session. Reload stays as an escape hatch.

Add a test:

```tsx
// frontend/src/components/__tests__/ErrorBoundary.test.tsx
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ErrorBoundary } from '../ErrorBoundary';

function Boom({ shouldThrow }: { shouldThrow: boolean }) {
  if (shouldThrow) throw new Error('synthetic-failure');
  return <div>recovered</div>;
}

describe('ErrorBoundary', () => {
  it('renders the fallback when a child throws and recovers on Try again', async () => {
    const user = userEvent.setup();
    // Suppress the expected error log so the test output stays quiet.
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    let shouldThrow = true;

    const { rerender } = render(
      <ErrorBoundary>
        <Boom shouldThrow={shouldThrow} />
      </ErrorBoundary>,
    );

    expect(screen.getByRole('alert')).toHaveTextContent(/something went wrong/i);
    expect(screen.getByText('synthetic-failure')).toBeInTheDocument();

    shouldThrow = false;
    await user.click(screen.getByRole('button', { name: /try again/i }));
    rerender(
      <ErrorBoundary>
        <Boom shouldThrow={shouldThrow} />
      </ErrorBoundary>,
    );
    expect(screen.getByText('recovered')).toBeInTheDocument();

    errSpy.mockRestore();
  });
});
```

---

### 3. `ErrorBanner` accessibility: `role="status"` for `info` is correct but `success` should also use `role="status"` with `aria-live="polite"`

**Category:** Robustness / accessibility
**Reviewer:** error-handling
**Severity:** low (correctness today, will surface if a screen-reader audit is done)

**What the code does:**

`frontend/src/components/ErrorBanner.tsx:23` —

```tsx
<div role={variant === 'error' ? 'alert' : 'status'} ... >
```

So `error` → `role="alert"` (implicit `aria-live="assertive"`, interrupts the screen reader); `success`/`info` → `role="status"` (implicit `aria-live="polite"`).

That's correct as far as it goes. But two gaps:

1. **No explicit `aria-live`** — most reference implementations belt-and-braces it (`role="alert" aria-live="assertive"` together) because some assistive-tech combos honor one or the other but not both. The W3C ARIA Authoring Practices recommends including both.
2. **No `aria-atomic="true"`** — without it, when `message` re-renders with new text (e.g., user clicks Approve, gets one error, then a different one), some screen readers announce only the diff, not the full new message.

**Why it matters:**

A user who finalizes a session and then triggers an error gets screen-reader output like "Failed to send." for one event and just "Anki" for the next, depending on the message diff.

**The improvement:**

```tsx
<div
  role={variant === 'error' ? 'alert' : 'status'}
  aria-live={variant === 'error' ? 'assertive' : 'polite'}
  aria-atomic="true"
  className={`error-banner error-banner--${variant}`}
>
```

Trivial change, low-medium impact, no test churn.

---

### 4. `ReviewHeader` 14 props is a code smell, but not the one the implementer flagged

**Category:** Architecture / decomposition
**Reviewer:** decomposition
**Severity:** low

**What the code does:**

`frontend/src/pages/review/ReviewHeader.tsx:5-21` lists 14 props split across three concerns:

- **Display state** (`session`, `hasImages`, `ankiStatus`, `pendingCardIds`) — 4 props
- **In-flight booleans** (`isBatchApproving`, `isFinalizing`, `isSendingToAnki`, `isDownloadingCsv`, `isExportingWithMedia`) — 5 props
- **Action callbacks** (`onRename`, `onBatchApprove`, `onFinalize`, `onSendToAnki`, `onDownloadCsv`, `onExportWithMedia`) — 6 props (though they listed 5; `onRename` is the 6th)

The implementer suggested splitting `<ReviewActions>` out. But the real smell is **the parallel `is*` + `on*` arrays** — every action has a "pending" boolean *and* a callback, and they're always passed together. That's a mutation-shaped API masquerading as discrete props.

**Why it matters:**

Adding a new action button (likely in M8/M9 for "regenerate this card" or similar) means **two new props** plus matching threads through `ReviewPage.tsx`. The 14 will grow to 16, then 18.

**The improvement (probably defer to next milestone):**

Pass the mutations as opaque objects rather than destructuring:

```tsx
interface ReviewAction {
  isPending: boolean;
  run: () => void;
}

interface Props {
  session: SessionWithStats;
  hasImages: boolean;
  ankiStatus: AnkiConnectStatusResponse | undefined;
  pendingCardIds: number[];
  rename: (id: number, name: string) => void;
  batchApprove: ReviewAction & { run: (ids: number[]) => void };
  finalize: ReviewAction;
  sendToAnki: ReviewAction;
  downloadCsv: ReviewAction;
  exportWithMedia: ReviewAction;
}
```

Then in `ReviewPage`:

```tsx
<ReviewHeader
  session={session}
  hasImages={Boolean(hasImages)}
  ankiStatus={ankiStatus}
  pendingCardIds={pendingCardIds}
  rename={(id, name) => renameMutation.mutate({ id, name })}
  finalize={{ isPending: finalizeMutation.isPending, run: () => finalizeMutation.mutate() }}
  // ...
/>
```

This is the same pattern react-query mutations already use internally (`{ mutate, isPending, ... }`), so adopting it locally matches the framework. **Don't apply this in this fix cycle** — it's an idiomatic refactor that should be its own commit; flagging here so it gets done in the next polish pass rather than accreting more props.

---

### 5. `CardEditor` `useState` cluster: the implementer's call (keep `useState`) is correct, but two are *coupled* and should at least be tied together

**Category:** Idiom
**Reviewer:** decomposition + idiom
**Severity:** low

**What the code does:**

`frontend/src/pages/review/CardEditor.tsx:28-33` —

```tsx
const [isEditing, setIsEditing] = useState(false);
const [isRejecting, setIsRejecting] = useState(false);
const [editFront, setEditFront] = useState(card.front);
const [editBack, setEditBack] = useState(card.back);
const [rejectReason, setRejectReason] = useState('');
const [rejectType, setRejectType] = useState<RejectionType>('unclear');
```

The implementer was right that a `useReducer` is overkill for 6 fields. But the editor is structurally a **mutually exclusive FSM**: at any time it's in mode `view | editing | rejecting`. With separate `isEditing` and `isRejecting` booleans, you can technically be in both — `setIsEditing(true)` while `isRejecting` is also true would render the edit form *before* the rejection form because of the if-else order. The render code happens to never produce that state, but the type allows it.

**Why it matters:**

Today: harmless, the click handlers never set both. Tomorrow: someone adds an "Approve" button to the rejection panel ("Approve and explain why this *would have* been rejected") and forgets to clear `isEditing`. The bug surfaces as "the wrong panel shows" which is hard to diagnose because both states are independently sane.

**The improvement (small, do now):**

Single `mode` state:

```tsx
type CardMode = 'view' | 'editing' | 'rejecting';
const [mode, setMode] = useState<CardMode>('view');
const [editFront, setEditFront] = useState(card.front);
const [editBack, setEditBack] = useState(card.back);
const [rejectReason, setRejectReason] = useState('');
const [rejectType, setRejectType] = useState<RejectionType>('unclear');

// ... mode === 'editing' replaces isEditing, etc.
```

Down to 5 hooks; impossible-state ruled out at the type level; call sites change from `setIsEditing(true)` to `setMode('editing')` (one line each). This is well within "keep useState, don't reach for useReducer" and addresses the actual coupling.

---

### 6. `CardEditor` resets draft state on `Cancel` only when *editing* — `Reject` cancel discards the reason but `Edit` cancel doesn't reset `editFront`/`editBack`

**Category:** Robustness / UX
**Reviewer:** decomposition + robustness
**Severity:** medium

**What the code does:**

`CardEditor.tsx:66` — Edit cancel:
```tsx
<button className="btn btn-secondary" onClick={() => setIsEditing(false)}>Cancel</button>
```

`CardEditor.tsx:94` — Reject cancel:
```tsx
<button className="btn btn-secondary" onClick={() => setIsRejecting(false)}>Cancel</button>
```

Compare with `handleReject` (line 40), which does `setRejectReason('')` after submit. So the rejection flow clears its draft on submit, but neither flow clears its draft on cancel.

Worse — the `useState` initialization (`useState(card.front)`) only reads `card.front` *once*. If the parent updates the card (e.g., via auto-correct mutation invalidating the cards query and the new `card.front` arrives), the editor's `editFront` is stale until the user clicks Edit→Cancel→Edit again. There's no `useEffect` re-syncing draft state to the latest prop.

**Why it matters:**

User flow:
1. User clicks Edit on card 5, types a draft, clicks Cancel.
2. User clicks Edit on card 5 again — sees their stale draft, not the original `card.front`. They might think their cancel didn't work, or that the cancel persisted (which it shouldn't have).
3. Worse: user clicks Auto-Correct (only available for rejected cards but illustrates the pattern), the card is updated with new front/back via mutation, then they click Edit — the textarea shows their *old* draft, not the auto-corrected text. They save, overwriting the correction.

This isn't theoretical — the rejected-status `card-actions` block at lines 117-122 has both Edit and Auto-Correct, so the bug is reachable.

**The improvement:**

Reset draft on cancel and re-sync to props on card change. With the FSM consolidation from Finding #5:

```tsx
const handleCancelEdit = () => {
  setEditFront(card.front);
  setEditBack(card.back);
  setMode('view');
};

const handleCancelReject = () => {
  setRejectReason('');
  setRejectType('unclear');
  setMode('view');
};

// And re-sync drafts when the card prop changes (e.g., after auto-correct):
useEffect(() => {
  if (mode === 'view') {
    setEditFront(card.front);
    setEditBack(card.back);
  }
}, [card.front, card.back, mode]);
```

Better still — `key={card.id}` on `<CardEditor>` (already present in `CardList.tsx:52`) means a *different* card forces a remount and fresh state, so the only stale-draft problem is when the *same* card's content changes underneath. The `useEffect` above handles that case.

---

### 7. `renderWithImages` uses non-global `let match` with capture but no test exercises the multi-image path

**Category:** Robustness / test gap
**Reviewer:** test sufficiency + correctness
**Severity:** medium

**What the code does:**

`frontend/src/pages/review/renderWithImages.tsx:7-46` walks `[IMAGE: ...]` markers via `pattern.exec(text)` in a loop. The `pattern` is `const`, with `g` flag, so `lastIndex` advances across `exec` calls — that's correct. But:

1. **`pattern` is module-level `const`** — wait, no, re-reading: it's defined *inside* the function, so each call gets a fresh regex. Good. (Earlier concern — a module-level `g`-flag regex with persistent `lastIndex` is a classic React footgun.)
2. **The fallback URL on `onError` percent-encodes a string that contains underscores** — `${sessionId}_${filename.replace(/ /g, '_')}` — and the implementer flagged this for sanity-check. `_` is in the set of unreserved characters per RFC 3986, so `encodeURIComponent` leaves it alone (`encodeURIComponent('a_b')` → `'a_b'`). Confirmed harmless.
3. **The test surface is zero.** No test in the diff exercises `renderWithImages`. The CardEditor test renders a card with no `[IMAGE:]` markers in the text. So:
   - Multi-image cards (`[IMAGE: a.png] some text [IMAGE: b.png]`) — untested.
   - Fallback `onError` swap (the implementer's flagged item #4) — untested.
   - Empty-text input, text-without-markers — untested.
   - Malformed marker (`[IMAGE: ]` with empty filename) — untested. The current code calls `imagesApi.getOriginalImageUrl(sessionId, '')`, which produces `/images/{id}/original/` (trailing slash, encoded `''` is `''`). The backend probably 404s on that, then the `onError` swap also produces a malformed URL.

**Why it matters:**

`renderWithImages` is the *one place* M7 changed image URL semantics. The implementer's note explicitly flagged the fallback as a "sanity-check" item, and there's no test asserting the sanity. If a future change to `imagesApi.getImageUrl` regresses the fallback URL shape (e.g., someone adds a leading slash), the bug ships silently because no card-with-image test exists.

**The improvement:**

Add a test for `renderWithImages`:

```tsx
// frontend/src/pages/review/__tests__/renderWithImages.test.tsx
import { render, screen, fireEvent } from '@testing-library/react';
import { renderWithImages } from '../renderWithImages';

describe('renderWithImages', () => {
  it('returns plain text unchanged when no markers are present', () => {
    render(<>{renderWithImages('just words', 1)}</>);
    expect(screen.getByText('just words')).toBeInTheDocument();
  });

  it('replaces [IMAGE: name] with an <img> using getOriginalImageUrl', () => {
    render(<>{renderWithImages('see [IMAGE: cat.png] now', 7)}</>);
    const img = screen.getByRole('img', { name: 'cat.png' });
    expect(img).toBeInTheDocument();
    expect(img.getAttribute('src')).toMatch(/\/images\/7\/original\/cat\.png$/);
    // surrounding text intact
    expect(screen.getByText(/see/)).toBeInTheDocument();
    expect(screen.getByText(/now/)).toBeInTheDocument();
  });

  it('handles multiple markers in one string', () => {
    render(<>{renderWithImages('[IMAGE: a.png][IMAGE: b.png]', 1)}</>);
    expect(screen.getAllByRole('img')).toHaveLength(2);
  });

  it('falls back to the stored-filename URL when the original 404s', () => {
    render(<>{renderWithImages('[IMAGE: my photo.png]', 3)}</>);
    const img = screen.getByRole('img', { name: 'my photo.png' });
    fireEvent.error(img);
    expect(img.getAttribute('src')).toMatch(/\/images\/3\/3_my_photo\.png$/);
  });
});
```

---

### 8. `ErrorBoundary` placement in `main.tsx` is *outside* `BrowserRouter` — correct for catching render errors, but the boundary itself never re-renders on route change

**Category:** Robustness
**Reviewer:** error-handling + React 19
**Severity:** low

**What the code does:**

`frontend/src/main.tsx:7-13`:

```tsx
<StrictMode>
  <ErrorBoundary>
    <App />
  </ErrorBoundary>
</StrictMode>
```

`App.tsx` wraps `<BrowserRouter>` inside the boundary. Good — that means errors thrown from any route's render path bubble up to the boundary.

But: when the boundary catches an error and shows the fallback, **navigating via the URL bar doesn't reset it**. The boundary holds `error: <Error>` in state until `reset()` is called. So a user who hits a render error on `/review/5`, then types `/` in the URL bar, still sees the fallback (the `<App />` tree under the boundary is unmounted because of the error state).

**Why it matters:**

The user's only recovery is the "Reload page" button (which works) or the "Try again" button (Finding #2 — which would re-render the *same* failing component and re-throw). There's no way to navigate *away* from a render error.

**The improvement:**

The cleanest fix is to push the boundary *inside* the router, so each route gets its own boundary that resets when the route changes:

```tsx
// App.tsx
<QueryClientProvider client={queryClient}>
  <BrowserRouter>
    <ErrorBoundary>
      <Layout />
    </ErrorBoundary>
  </BrowserRouter>
</QueryClientProvider>
```

Or, more granular, per-route:

```tsx
<Route
  path="/review/:sessionId"
  element={
    <ErrorBoundary key="review">
      <ReviewPage />
    </ErrorBoundary>
  }
/>
```

Per-route boundaries would also let the user navigate away from a broken `/review/5` to `/` without seeing the fallback.

The simplest fix without re-architecting: reset the boundary on route change. With React Router 6+:

```tsx
// ErrorBoundary.tsx — accept resetKeys; reset when any change.
// Or wrap children with a route-aware reset:
function RouteAwareBoundary({ children }: { children: ReactNode }) {
  const location = useLocation();
  return <ErrorBoundary key={location.pathname}>{children}</ErrorBoundary>;
}
```

`key={location.pathname}` forces remount on navigation, which resets the boundary state.

**Recommendation:** apply this fix. It's small, removes a real UX gap (stuck on the fallback after a render error), and keeps the boundary's API unchanged.

---

### 9. `App.tsx` `QueryClient` is constructed at module scope — survives strict-mode double-invocation, but no `staleTime` / `gcTime` / global error handler

**Category:** Idiom / production-readiness
**Reviewer:** React 19 + idiom
**Severity:** low

**What the code does:**

`frontend/src/App.tsx:9` — `const queryClient = new QueryClient();` at module top.

This is fine for tests-don't-hit-it (each test builds its own via `createTestQueryClient`), but in production it has the defaults: `staleTime: 0`, no global `onError`. So:

- Every component remount refetches.
- Failed mutations log nothing globally; each mutation must define its own `onError`. M7 does this consistently in `ReviewPage` and `PromptsPage` (good), but anywhere a future contributor forgets, the error silently disappears.

**Why it matters:**

Forward-looking: the next batch of mutations will probably skip `onError` (it's boilerplate), and silent-failure regressions creep back in *after* M7 explicitly fixed them.

**The improvement (defer; flag for next polish pass):**

```tsx
const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30_000,  // a single re-render of HomePage shouldn't refetch
      gcTime: 5 * 60_000,
    },
    mutations: {
      onError: (error) => {
        // Console-log here is the floor — replace with a global toast/logger later.
        console.error('Mutation failed:', error);
      },
    },
  },
});
```

The mutation-level `onError` overrides won't conflict — they fire *before* the global one (TanStack Query 5 docs).

---

### 10. `useEffect` in `ReviewHeader` for rename-input focus has a stale-closure trap if `session.display_name` changes mid-rename

**Category:** React 19 / correctness
**Reviewer:** React 19 + correctness
**Severity:** low

**What the code does:**

`frontend/src/pages/review/ReviewHeader.tsx:49-54`:

```tsx
useEffect(() => {
  if (isRenamingSession && renameInputRef.current) {
    renameInputRef.current.focus();
    renameInputRef.current.select();
  }
}, [isRenamingSession]);
```

Strict mode runs effects twice. The first invocation focuses + selects; the second does too — fine, idempotent. But: if a parent re-render changes `session.display_name` *while* `isRenamingSession` is true (e.g., another tab finalizes the rename), the input value is bound to `renameValue` (local state), which was seeded from `session.display_name || session.filename` at the moment Edit was clicked. The local state diverges from the server state, and the user's keystrokes overwrite the just-arrived update.

**Why it matters:**

In practice, rename is a single-user-single-tab operation, so this is rare. But it's a class of bug — local-edit state vs. server state desync — that recurs in `CardEditor` (Finding #6) and would in any future inline-editor.

**The improvement:**

Same general fix as Finding #6 — re-sync `renameValue` to `session.display_name` on prop change, and clear it on commit/cancel:

```tsx
const handleStartRename = () => {
  setRenameValue(session.display_name || session.filename);
  setIsRenamingSession(true);
};

const handleCommitRename = () => {
  const trimmed = renameValue.trim();
  if (trimmed && trimmed !== (session.display_name || session.filename)) {
    onRename(session.id, trimmed);
  }
  setIsRenamingSession(false);
};
```

Already mostly done — the existing `onClick` handler does `setRenameValue(session.display_name || session.filename)` (line 94), which is the same fix. Apply consistency to the cancel path (`Escape` already does it at line 83) but the **`onBlur` path doesn't reset `renameValue`** — it just clears `isRenamingSession`, leaving stale `renameValue` for the next time. Add `setRenameValue('')` to `onBlur` for symmetry. Minor.

---

### 11. Test coverage gaps: `ReviewHeader`, `CardList`, and `ErrorBoundary` have zero tests

**Category:** Test sufficiency
**Reviewer:** test sufficiency
**Severity:** medium

**What the code does:**

The diff added `frontend/src/pages/review/__tests__/CardEditor.test.tsx` (3 tests) and 2 imagesApi tests in `client.test.ts`. New components without coverage:

- `ReviewHeader.tsx` — 171 lines, 14 props, the rename-flow FSM (Finding #10), the conditional buttons by session status — **zero tests**.
- `CardList.tsx` — 65 lines, the filter dropdown wiring, the empty/loading/list rendering branches — **zero tests**.
- `ErrorBoundary.tsx` — the entire raison-d'etre of M7's error story — **zero tests** (Finding #2).
- `ErrorBanner.tsx` — the second pillar of M7's error story — **zero tests**.
- `renderWithImages.tsx` — the percent-encoding fix lives partly here — **zero tests** (Finding #7).
- `PdfPreviewStep.tsx`, `MarkdownPreviewStep.tsx` — extracted from UploadPage; **zero direct tests** (the existing UploadPage test reaches the page-selection screen, which is a partial smoke test for `PdfPreviewStep`, but `MarkdownPreviewStep` is fully untested).

**Why it matters:**

The CardEditor tests and the imagesApi tests are good but they're a thin sliver of the M7 surface. The implementer's report flagged "test sufficiency" was a judgement call — fair, but the call left an asymmetric coverage map: the *small, mechanical* changes (URL encoding) are tested, while the *larger, riskier* changes (component split, error pillar) are not.

**The improvement:**

Minimum coverage to add:

1. **ErrorBanner test** — assert `role="alert"` on error variant, `role="status"` on success/info, dismiss button fires callback (Finding #3 if applied: also assert `aria-live`/`aria-atomic`).
2. **ErrorBoundary test** — see Finding #2.
3. **CardList test** — given 3 cards, asserts 3 `CardEditor`s render (one per card); changing filter fires `onFilterChange`; empty array shows empty-state; `cardsLoading=true` shows loading state.
4. **ReviewHeader test** — given a session with `pending_count > 0`, "Approve All" appears; with `pending_count === 0` and `card_count > 0` and `status !== 'finalized'`, "Finalize Session" appears; clicking rename pencil enters rename mode and focus lands on the input.
5. **renderWithImages test** — Finding #7.

Targeting +12-15 tests gets the new components from "untouched" to "smoke-tested." Still well within M7's "lightweight" remit.

---

### 12. `ReviewHeader` uses `confirm()` for batch-approve confirmation

**Category:** Robustness / UX
**Reviewer:** error-handling + idiom
**Severity:** low

**What the code does:**

`frontend/src/pages/review/ReviewHeader.tsx:117-124`:

```tsx
onClick={() => {
  if (confirm(`Approve all ${session.pending_count} pending cards?`)) {
    if (pendingCardIds.length > 0) {
      onBatchApprove(pendingCardIds);
    }
  }
}}
```

`window.confirm()` is exactly the kind of native browser dialog that M7 *removed* with the `alert()` cleanup. The ROADMAP's M7 goal phrased it as "replace any current ad-hoc `alert()` or silent failures" — `confirm()` wasn't called out by name, but it's the same UX pattern (modal browser dialog, blocks the event loop, can't be tested without `vi.spyOn(window, 'confirm')`).

**Why it matters:**

Inconsistent with the rest of M7's UX direction; not test-friendly (the hidden CardEditor "Save" path is testable without confirms; this one isn't).

**The improvement (defer):**

A small in-app modal (or two-step "click again to confirm" pattern). Out of scope for this fix cycle but worth flagging — leaving it pending the next polish pass.

---

## Summary table

| # | Finding | Severity | Action this cycle |
|---|---|---|---|
| 1 | Legacy `error-message` divs in PdfPreviewStep + MarkdownPreviewStep | medium | **Apply** — replace with `ErrorBanner` |
| 2 | `ErrorBoundary` reload is heavy-handed; no test | medium | **Apply** — soften default fallback (Try again + Reload), add test |
| 3 | `ErrorBanner` missing explicit `aria-live` / `aria-atomic` | low | **Apply** — trivial |
| 4 | `ReviewHeader` 14-prop API; `is*`+`on*` mutation pairs | low | Defer (idiomatic refactor; flag for next pass) |
| 5 | `CardEditor` `isEditing`/`isRejecting` allows impossible state | low | **Apply** — single `mode` state |
| 6 | `CardEditor` cancel doesn't reset draft; no re-sync on prop change | medium | **Apply** — reset on cancel + `useEffect` re-sync |
| 7 | `renderWithImages` zero tests; multi-image and fallback unverified | medium | **Apply** — add tests |
| 8 | `ErrorBoundary` doesn't reset on route change | low | **Apply** — `key={location.pathname}` wrapper |
| 9 | `QueryClient` lacks defaults / global `onError` | low | Defer (forward-looking; flag for next pass) |
| 10 | `ReviewHeader` rename onBlur leaves stale `renameValue` | low | **Apply** — minor consistency fix |
| 11 | Zero tests for ReviewHeader/CardList/ErrorBoundary/ErrorBanner | medium | **Apply** (subset) — ErrorBoundary + ErrorBanner + CardList + ReviewHeader smoke + renderWithImages |
| 12 | `ReviewHeader` uses `window.confirm()` | low | Defer |

**Cycle 1 plan:** apply Findings 1, 2, 3, 5, 6, 7, 8, 10, 11. Defer 4, 9, 12 to a future polish pass.

**Counts:** 0 critical / 0 high / 5 medium / 7 low.
