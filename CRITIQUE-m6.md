# Critique: Milestone 6 — Frontend test scaffolding

Multi-lens review of the M6 diff (`cf73a8e..HEAD`) covering only files under `frontend/`. Four lenses applied in parallel:

- **(a) Test correctness** — do these tests actually verify what they claim?
- **(b) React 19 + vitest 2.x patterns** — anything older guides get wrong for this stack
- **(c) Maintainability / DRY** — does the helper scale to more pages?
- **(d) Coverage gaps** — what important behaviour is untested?

Files in scope:
- `frontend/src/api/__tests__/client.test.ts`
- `frontend/src/pages/__tests__/HomePage.test.tsx`
- `frontend/src/pages/__tests__/UploadPage.test.tsx`
- `frontend/src/test/render-with-providers.tsx`
- `frontend/src/setupTests.ts`
- `frontend/vitest.config.ts`

Severity legend: **High** (test gives a false signal — passes when code is broken, or fails for the wrong reason), **Medium** (correctness is fine but the pattern will hurt as the suite grows), **Low** (polish / nice-to-have).

---

## Findings

### 1. Loading-state test uses a never-resolving Promise — leaks across tests, blocks teardown

**Category:** Robustness / Test correctness
**Reviewer:** (a) Test correctness, (b) React 19 patterns
**Severity:** **High**
**Source:** New discovery (flagged in prompt)

**What your code does:**
`frontend/src/pages/__tests__/HomePage.test.tsx:26`

```tsx
vi.mocked(sessionsApi.list).mockReturnValueOnce(new Promise(() => {}));
renderWithProviders(<HomePage />);
expect(screen.getByText(/loading sessions/i)).toBeInTheDocument();
```

The query function is given a Promise that never resolves and never rejects. The test reads "still loading" synchronously, so the assertion passes — but:

1. **The promise survives the test.** When the test finishes, react-query's `QueryClient` still holds an in-flight query referencing that pending promise. With `gcTime: 0` (your test client) the cache is GC'd, but the promise itself is still referenced by the `queryFn`'s closure until the test process exits. In a longer suite this is one leaked promise per test invocation × every test file that adopts the pattern.
2. **`HomePage` also schedules `refetchInterval: 5000`** (`HomePage.tsx:162`). When the timer fires after the test ends (in another test running back-to-back in the same worker), react-query attempts a refetch against a stale mock — your other test may see `mockResolvedValueOnce` consumed by the wrong call. This is exactly the cross-test pollution that flakes out CI.
3. **`mockReturnValueOnce`** with a never-pending promise is a footgun: any subsequent `vi.mocked(sessionsApi.list)` call (e.g. the refetch interval, or `invalidateQueries`) falls through to the auto-mock returning `undefined`, which crashes the queryFn.

**What production does instead:**

The TanStack Query docs specifically say *"the easiest way to test the loading state is to assert on the synchronous render before the queryFn resolves"* — which is what you want — **but** they consistently use a `Promise` that resolves later (after the assertion) inside the same test, not one that hangs forever. The two clean approaches:

```tsx
// Option A — resolve in the same test, after asserting loading:
let resolveList: (v: { data: never[] }) => void;
const listPromise = new Promise<{ data: never[] }>((r) => { resolveList = r; });
vi.mocked(sessionsApi.list).mockReturnValueOnce(listPromise);

renderWithProviders(<HomePage />);
expect(screen.getByText(/loading sessions/i)).toBeInTheDocument();

resolveList!({ data: [] });
await screen.findByText(/no sessions yet/i); // flushes the queryFn
```

```tsx
// Option B — disable the polling interval inside the test wrapper:
// add a `defaultOptions.queries.refetchInterval: false` to createTestQueryClient,
// and resolve the queryFn promise as in Option A.
```

Also call `queryClient.clear()` (or use `cleanup`) in an `afterEach` to drop in-flight queries.

**Why it matters:**
This is the canonical "fake-leak" anti-pattern in async React tests. It will look fine until you have ~30 tests and an intermittent CI failure that points to a different test entirely. The fix is mechanical and pre-empts hours of debugging.

**The improvement:**
1. Replace the never-pending promise with a resolvable one, asserting loading before resolution.
2. In `createTestQueryClient`, add `refetchInterval: false` and `refetchOnWindowFocus: false` to defaults.
3. Add `afterEach(() => queryClient.clear())` (or have `renderWithProviders` register its own afterEach via `RTL`'s `cleanup`-style hook). Even simpler: pass a fresh client per render (already done) but also call `queryClient.cancelQueries()` in test teardown.

**Resources:**
- [TanStack Query Testing guide](https://tanstack.com/query/v5/docs/framework/react/guides/testing) — `retry: false` + per-test client
- [Testing Library async docs](https://testing-library.com/docs/dom-testing-library/api-async) — `findBy`, `waitFor`

---

### 2. `useNavigate` is not mocked, so navigation behaviour is invisible to tests

**Category:** Coverage gap
**Reviewer:** (d) Coverage gaps
**Severity:** **High**
**Source:** New discovery

**What your code does:**
Both `HomePage` and `UploadPage` rely on `useNavigate()` for transitions:

- `HomePage.tsx:215` — `navigate('/upload')` on the "Upload New PDF" button
- `HomePage.tsx:128` — `navigate('/review/${session.id}')` on the "Review Cards" button
- `UploadPage.tsx:47` — `navigate('/review/${response.data.id}')` on `startGeneration` success
- `UploadPage.tsx:55` — `navigate('/review/${response.data.id}')` on legacy upload success

None of the existing tests assert that any of these navigations happen. The "Upload" button click handler is the entire purpose of the home page button — it is currently uncovered.

**What production does instead:**

Two idiomatic options for react-router v7:

```tsx
// Option A: Mock useNavigate (lightweight, used most often):
const navigateSpy = vi.fn();
vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual<typeof import('react-router-dom')>('react-router-dom');
  return { ...actual, useNavigate: () => navigateSpy };
});

// then in test:
await user.click(screen.getByRole('button', { name: /upload new pdf/i }));
expect(navigateSpy).toHaveBeenCalledWith('/upload');
```

```tsx
// Option B: Render the actual router with multiple routes and a location reader:
function LocationReader() {
  const loc = useLocation();
  return <div data-testid="location">{loc.pathname}</div>;
}
// Wrap in MemoryRouter + Routes/Route, click, then read /upload from data-testid.
```

Option A is faster and closer to a unit test; Option B is closer to integration and exercises the real router.

**Why it matters:**
The "Upload PDF" button is the most-clicked element on `HomePage`. If a future refactor swaps it to a `<Link>` or changes the path, your test suite stays green. That's the false-confidence failure mode of smoke tests — they confirm the component renders but not that it does anything.

**The improvement:**
Add at least:
- `HomePage`: clicking "Upload New PDF" navigates to `/upload`.
- `UploadPage`: on `sessionsApi.upload` success, navigate to `/review/${id}` is called.

This is two small tests (~15 lines each) and unlocks regression coverage on the most failure-prone wiring in the app.

**Resources:**
- [TestingLibrary — React Router example](https://testing-library.com/docs/example-react-router/) — both router-driven and mock-driven approaches
- [react-router v7 Testing](https://reactrouter.com/start/framework/testing)

---

### 3. `client.test.ts` doesn't verify `axios.create` config (baseURL, default headers)

**Category:** Coverage gap / Robustness
**Reviewer:** (a) Test correctness, (d) Coverage gaps
**Severity:** **Medium**
**Source:** New discovery

**What your code does:**
`client.test.ts` mocks `axios.create` to return a stub instance, but never asserts that `axios.create` was called with the right `baseURL` (`'/api/v1'` in prod, `'http://localhost:8000/api/v1'` in dev) or default `'Content-Type': 'application/json'` header. The current 7 tests verify *call-site* shape (URL paths, payloads) but a regression that, say, dropped the `baseURL` and made every request go to `/sessions/` (root-relative) would still pass.

```ts
// What you have:
vi.mock('axios', () => ({
  default: {
    create: vi.fn(() => mockInstance),
  },
}));
// `create` is never asserted on.
```

**What production does instead:**

```ts
import axios from 'axios';
// after importing client:
const createSpy = vi.mocked(axios.create);
expect(createSpy).toHaveBeenCalledTimes(1);
expect(createSpy).toHaveBeenCalledWith(
  expect.objectContaining({
    baseURL: expect.stringMatching(/\/api\/v1$/),
    headers: expect.objectContaining({ 'Content-Type': 'application/json' }),
  }),
);
```

**Why it matters:**
This is the only place in the test suite that exercises module-load behaviour. The whole point of using `vi.hoisted` in this file was to control what happens at `axios.create` time — but you don't then *assert* what was passed. Adding the assertion is two lines and closes the loop.

**The improvement:**
Add a single test in `client.test.ts`:

```ts
it('creates an axios instance with the API base URL and JSON default header', () => {
  expect(vi.mocked((await import('axios')).default.create))
    .toHaveBeenCalledWith(expect.objectContaining({
      baseURL: expect.stringContaining('/api/v1'),
      headers: { 'Content-Type': 'application/json' },
    }));
});
```

(Or, simpler: import axios at the top of the test, hold a reference to `vi.mocked(axios.create)`, assert in a top-level `it`.)

---

### 4. `vi.clearAllMocks` in afterEach + `mockReset` in beforeEach is redundant and confusing

**Category:** Idiom / DRY
**Reviewer:** (a) Test correctness, (c) Maintainability
**Severity:** **Low**
**Source:** New discovery

**What your code does:**
`client.test.ts:24-33` resets each method explicitly in `beforeEach` AND calls `vi.clearAllMocks()` in `afterEach`. The vitest docs are explicit:

- `mockReset()` resets implementation AND clears call history.
- `mockClear()` clears call history only.
- `vi.clearAllMocks()` is `mockClear` over every mock.

So after each test you `clearAllMocks` (clears history), then before the next test you `mockReset` (clears history *again* and drops the implementation). The double-reset is harmless but suggests the author wasn't sure which one they needed.

**What production does instead:**

```ts
beforeEach(() => {
  vi.clearAllMocks(); // clear call history but keep implementation
});
// or — if you want a clean implementation each time:
afterEach(() => {
  vi.resetAllMocks();
});
// Pick one, document why.
```

The simplest correct form for this file:

```ts
afterEach(() => { vi.resetAllMocks(); });
// (drops the per-method mockReset block in every describe)
```

**Why it matters:**
Cargo-culted setup/teardown grows. Every new test file is going to copy this pattern. Five files in, you have 50 lines of mock-reset boilerplate that's all the same. Set it once in `setupTests.ts` (or a global `afterEach`) and remove from individual files.

**The improvement:**
Move `afterEach(() => vi.resetAllMocks())` into `setupTests.ts` or add `clearMocks: true` / `mockReset: true` to `vitest.config.ts.test`. Drop the per-describe `beforeEach` resets.

```ts
// vitest.config.ts:
test: {
  // ...
  clearMocks: true,   // resets mock.calls between tests
  // OR
  mockReset: true,    // also resets implementations (more aggressive)
}
```

**Resources:**
- [Vitest config — `mockReset` / `clearMocks`](https://vitest.dev/config/#mockreset)

---

### 5. `UploadPage.tsx` file input has no accessible label — test queries via `container.querySelector`

**Category:** Architecture / Testability
**Reviewer:** (a) Test correctness, (c) Maintainability
**Severity:** **Medium**
**Source:** Existing — flagged in prompt and in `REVIEW-m6-frontend-tests.md`

**What your code does:**
`UploadPage.tsx:374-380` renders `<input type="file" accept=".pdf,.zip" ... className="file-input" />` with no `<label>`, no `aria-label`, no `id`. The test then has to reach for it via `container.querySelector('input[type="file"]')`, which:

1. Couples the test to "there is exactly one file input on the page" — true now, false the moment a markdown-specific input is added.
2. Misses the *real* bug: this input is invisible to screen readers and to users who tab through the form. `getByLabelText` failing in a test is a smell that the production component is also failing accessibility.

**What production does instead:**
Add an `aria-label` (cheapest fix):

```tsx
<input
  type="file"
  accept=".pdf,.zip"
  aria-label="Upload PDF or ZIP file"
  onChange={handleFileSelect}
  className="file-input"
/>
```

Then the test becomes:

```ts
const fileInput = screen.getByLabelText(/upload pdf or zip file/i);
```

This is a one-line product change that simultaneously fixes a11y and lets you delete `container.querySelector` from the test. The user's own REVIEW.md flags this as M7 polish, but the test suite is the place that will keep biting until you fix it.

**Why it matters:**
Every future upload-related test will copy `container.querySelector('input[type="file"]')`. That's a brittle anchor in your test infrastructure for what's actually a 5-character source change.

**The improvement:**
Add `aria-label="Upload PDF or ZIP file"` to the input in `UploadPage.tsx:374`. Update both UploadPage tests to use `getByLabelText`. Drop the `container` capture from `renderWithProviders` calls.

**Note:** The task prompt says *"don't add new test files in this pass — focus on fixing the existing 11 tests."* This change is *fixing* an existing test query, not adding new tests, so it's in scope. The product-side `aria-label` change is similarly a test-ergonomics fix.

---

### 6. `userEvent` is set up inside the test (not via `setup()` once per file)

**Category:** Idiom
**Reviewer:** (b) React 19 + vitest 2.x patterns
**Severity:** **Low**
**Source:** New discovery

**What your code does:**
`UploadPage.test.tsx:37` — `const user = userEvent.setup();` is inside the test body. Fine for one test, but if you add a second interaction-driven test you'll repeat the line. Both pages will accumulate this.

**What production does instead:**
Pattern recommended by `@testing-library/user-event` v14 docs: set up once per test (yes, per test, because user-event mutates internal pointer state) but lift it to a shared helper if it carries options:

```ts
// in renderWithProviders.tsx:
import userEvent from '@testing-library/user-event';

export function renderWithProvidersAndUser(ui: ReactElement, opts: ProviderOptions = {}) {
  const user = userEvent.setup(); // applyAccept etc. configurable here
  const result = renderWithProviders(ui, opts);
  return { ...result, user };
}
```

Then tests become:

```ts
const { user, container } = renderWithProvidersAndUser(<UploadPage />);
await user.upload(fileInput, file);
```

**Why it matters:**
Currently each test repeats the setup line. Once you add 5–10 tests across more pages, the helper saves real boilerplate. Not urgent, but the right time to add it is now while there are only 2 tests using it.

**The improvement:**
Add `renderWithProvidersAndUser` to `render-with-providers.tsx` and adopt in the existing `UploadPage.test.tsx`.

---

### 7. `renderWithProviders` returns the `queryClient` but no test uses it — sets a misleading expectation

**Category:** DRY / API design
**Reviewer:** (c) Maintainability
**Severity:** **Low**
**Source:** New discovery

**What your code does:**
`render-with-providers.tsx:35,47` — the return type is `RenderResult & { queryClient: QueryClient }` and the function explicitly returns `{ ...result, queryClient: client }`. None of the three test files destructure `queryClient`. It's there for future use, but until something needs it, it adds API surface without exercise.

**What production does instead:**
Either keep it (with a one-line comment explaining when to reach for it) or drop it until a test needs to call `queryClient.setQueryData` to seed cache. The current state is a lifeboat with no test in it, so when M7 adds the first test that needs to seed cache, the contract may have drifted.

**Why it matters:**
Minor; mostly a comment-or-prune nit. But the helper is also missing common conveniences:
- No `route` is *asserted* anywhere. If a test passes `route: '/review/5'`, the helper doesn't expose `useLocation()` — so the caller has no way to verify navigation outcome without rendering an extra route reader.
- No way to pre-seed `queryClient.setQueryData` before render (you can do it via the optional `queryClient` param, but nobody does).

**The improvement:**
Add a one-line comment in `render-with-providers.tsx` next to the returned `queryClient` explaining when to use it, and add a `seedQueries?: (qc: QueryClient) => void` callback to `ProviderOptions` for the M7 case where you'll want pre-seeded data.

---

### 8. Empty-state test has a soft assertion (`>= 1`) that hides the actual contract

**Category:** Test correctness
**Reviewer:** (a) Test correctness
**Severity:** **Low**
**Source:** New discovery

**What your code does:**
`HomePage.test.tsx:44-45`:

```tsx
const uploadButtons = screen.getAllByRole('button', { name: /upload/i });
expect(uploadButtons.length).toBeGreaterThanOrEqual(1);
```

In the empty-state branch the source actually renders **two** "Upload" buttons (header CTA + empty-state CTA — the comment in the test says so explicitly: `"Two 'Upload' buttons in the empty state branch"`). But the assertion accepts 1. If a future refactor accidentally drops the empty-state CTA, the test still passes.

**What production does instead:**
Pin the actual count, or use `toHaveLength`:

```tsx
expect(uploadButtons).toHaveLength(2);
// or, if you want to allow growth, assert each button distinguishably:
expect(screen.getByRole('button', { name: /upload new pdf/i })).toBeInTheDocument();
expect(screen.getByRole('button', { name: /^upload pdf$/i })).toBeInTheDocument();
```

**Why it matters:**
The test comment says "Two Upload buttons" but the assertion says "≥ 1" — if it's worth commenting, it's worth asserting. Soft assertions accumulate; eventually they're the reason the suite "passes" while the UI is broken.

**The improvement:**
Either `toHaveLength(2)` or two named-role assertions.

---

### 9. No error-path tests for either page

**Category:** Coverage gap
**Reviewer:** (d) Coverage gaps
**Severity:** **Medium**
**Source:** New discovery

**What your code does:**
- `HomePage.tsx:207-209` renders an error block when `useQuery` errors:
  ```tsx
  if (error) {
    return <div className="error">Error loading sessions: {String(error)}</div>;
  }
  ```
  No test covers this branch.

- `UploadPage.tsx:423-427` renders an error message when any of three mutations errors:
  ```tsx
  {hasError && (
    <div className="error-message">Error uploading file: {String(errorMessage)}</div>
  )}
  ```
  No test covers this branch.

These are the two branches users will see when the backend is down. Smoke-test value: **high**.

**What production does instead:**
Mock the API to reject and assert the error UI:

```tsx
it('shows an error message when sessionsApi.list rejects', async () => {
  vi.mocked(sessionsApi.list).mockRejectedValueOnce(new Error('boom'));
  renderWithProviders(<HomePage />);
  expect(await screen.findByText(/error loading sessions/i)).toBeInTheDocument();
});
```

This is two short tests (one per page) that pay dividends every time the error UX is touched.

**Why it matters:**
"Loading + empty" is the happy path. Production failure paths are where users get confused — a regression that breaks the error message is exactly the kind of silent bug a smoke suite is supposed to catch.

**The improvement:**
Add one error-path test per page. (Note: prompt says no *new test files*; both can be added inside the existing `HomePage.test.tsx` and `UploadPage.test.tsx`.)

---

### 10. `vitest.config.ts` doesn't enable jest-dom global types or set `clearMocks`

**Category:** Idiom / DRY
**Reviewer:** (b) React 19 + vitest 2.x patterns
**Severity:** **Low**
**Source:** New discovery

**What your code does:**
`vitest.config.ts` is clean but missing two small quality-of-life flags vitest 2.x recommends:

- `clearMocks: true` (or `mockReset: true`) — see Finding #4. Removes the per-file boilerplate.
- `restoreMocks: true` — restores spies after each test; harmless and protects against forgotten `vi.spyOn` cleanup.
- A `coverage.thresholds` block (commented-out is fine for now, gives the next dev a starting point).

**What production does instead:**
```ts
test: {
  environment: 'jsdom',
  globals: true,
  setupFiles: ['./src/setupTests.ts'],
  css: false,
  clearMocks: true,
  restoreMocks: true,
  coverage: {
    provider: 'v8',
    reporter: ['text', 'html'],
    include: ['src/**/*.{ts,tsx}'],
    exclude: [...],
    // thresholds: { lines: 60, branches: 50, functions: 50, statements: 60 },
  },
},
```

**Why it matters:**
You have one chance, in M6, to set the testing convention for the rest of the frontend. Set the right defaults here so M7's tests inherit them without thought.

---

### 11. `vitest.config.ts` doesn't `pool: 'forks'` — risk of jsdom global pollution under default `threads`

**Category:** Robustness
**Reviewer:** (b) React 19 + vitest 2.x patterns
**Severity:** **Low**
**Source:** New discovery

**What your code does:**
Vitest 2.x's default pool is `'threads'`. With `environment: 'jsdom'`, every worker creates its own jsdom instance, but in-thread tests share a single jsdom — and in React 19 strict-mode + `useTransition`, occasional global-state bleed is the issue people hit. The vitest team recommends `pool: 'forks'` or `pool: 'vmThreads'` for React-heavy projects on jsdom.

**What production does instead:**
```ts
test: {
  pool: 'forks', // safer isolation for jsdom + React 19 concurrent features
  poolOptions: {
    forks: { singleFork: false },
  },
}
```

**Why it matters:**
Right now you have 11 tests; isolation isn't biting. At 50 tests with `useTransition` in `UploadPage` (when M7 lands), a flaky test from shared state will cost you a half day. Setting it once now is free.

**The improvement:**
Add `pool: 'forks'` to vitest.config.ts.

---

### 12. `MemoryRouter` is fine for v7 today but the helper hides the seam — `createMemoryRouter` is the v7-native form

**Category:** Idiom
**Reviewer:** (b) React 19 + vitest 2.x patterns
**Severity:** **Low**
**Source:** New discovery

**What your code does:**
`render-with-providers.tsx` uses `<MemoryRouter initialEntries={[route]}>`. `react-router-dom` v7 still ships `MemoryRouter`, so this works — but the v7-native pattern is `createMemoryRouter` + `<RouterProvider router={...} />`, which is what enables loaders / actions / data routes. If M7 starts using react-router data APIs, `MemoryRouter` won't suffice and the helper has to be rewritten.

**What production does instead:**
Either accept that `MemoryRouter` is the simpler form for component tests (and document that the helper is intentionally non-data-router), or pre-emptively switch:

```tsx
import { createMemoryRouter, RouterProvider } from 'react-router-dom';

function Wrapper({ children }) {
  const router = createMemoryRouter(
    [{ path: '*', element: children }],
    { initialEntries: [route] },
  );
  return <RouterProvider router={router} />;
}
```

**Why it matters:**
Mostly forward-looking. `MemoryRouter` is supported through v7 and into v8 — no panic. But the user's REVIEW.md correctly identifies this as a single point-of-change in the helper, so adding a one-line comment now ("If we adopt data routers in M7+, swap to createMemoryRouter") is a free hint for future-you.

**The improvement:**
Add a `// NOTE: data routers (loaders/actions) need createMemoryRouter — swap if needed in M7` comment near the `MemoryRouter` line. No code change required today.

---

### 13. `axios` mock factory uses `default` only — a `client.ts` import of a named axios export would silently break

**Category:** Robustness
**Reviewer:** (a) Test correctness
**Severity:** **Low**
**Source:** New discovery

**What your code does:**
```ts
vi.mock('axios', () => ({
  default: { create: vi.fn(() => mockInstance) },
}));
```

This mocks only the default export. If `client.ts` is later refactored to `import { AxiosError } from 'axios'` (e.g., for typed error narrowing in retry logic), that import returns `undefined` from the mock and TypeScript won't catch it (because `vi.mock` is hoisted before type-checking).

**What production does instead:**

Use `importActual` to retain real exports for everything except the parts you want to override:

```ts
vi.mock('axios', async () => {
  const actual = await vi.importActual<typeof import('axios')>('axios');
  return {
    ...actual,
    default: { ...actual.default, create: vi.fn(() => mockInstance) },
  };
});
```

This is the vitest docs' recommended form for mocking part of a module while preserving the rest.

**Why it matters:**
Currently `client.ts` only uses `axios.create` — so the simpler mock works. The moment a refactor reaches for `axios.isAxiosError`, `AxiosError`, or `CancelToken`, the test crashes obscurely. Defensive form is two extra lines.

**The improvement:**
Switch to the `importActual` pattern shown above.

---

### 14. No test for `imagesApi.getImageUrl` URL-construction logic

**Category:** Coverage gap
**Reviewer:** (d) Coverage gaps
**Severity:** **Low**
**Source:** New discovery

**What your code does:**
`client.ts:120-125` exposes:

```ts
export const imagesApi = {
  getImageUrl: (sessionId, filename) => `${API_BASE_URL}/images/${sessionId}/${filename}`,
  getOriginalImageUrl: (sessionId, filename) =>
    `${API_BASE_URL}/images/${sessionId}/original/${encodeURIComponent(filename)}`,
};
```

Note the inconsistency: `getImageUrl` does *not* `encodeURIComponent` the filename, but `getOriginalImageUrl` does. A filename with `?` or `#` or spaces will break `getImageUrl` silently. There's no test that pins this contract — the asymmetry is itself a bug magnet.

**What production does instead:**
Two-line test:

```ts
it('imagesApi.getImageUrl encodes session id but does NOT encode filename (current behaviour)', () => {
  const url = imagesApi.getImageUrl(7, 'a b.png');
  expect(url).toMatch(/\/images\/7\/a b\.png$/); // documents current behaviour
});
```

Or — better — fix the inconsistency by encoding both, and make the tests assert that.

**Why it matters:**
Either you have intentional asymmetric encoding (in which case write the test that pins it) or you have a real bug (in which case fix it). Silent inconsistency is the worst of both.

**The improvement:**
Decide and document:
1. If both should encode, change `getImageUrl` to use `encodeURIComponent`.
2. Add tests for both.

(Out of M6 scope per prompt — flag for M7. **Not a fix-this-cycle item.**)

---

## Summary

| #  | Finding                                                                    | Category               | Severity | Reviewer(s)            | In M6 scope?                |
|----|----------------------------------------------------------------------------|------------------------|----------|------------------------|-----------------------------|
| 1  | Loading-state test uses never-resolving Promise                            | Robustness             | High     | (a), (b)               | Yes — fix this cycle        |
| 2  | `useNavigate` not mocked, navigation behaviour untested                    | Coverage gap           | High     | (d)                    | Yes — add to existing files |
| 3  | `axios.create` config not asserted                                         | Coverage / Robustness  | Medium   | (a), (d)               | Yes — add to existing file  |
| 4  | Redundant mockReset + clearAllMocks                                        | Idiom / DRY            | Low      | (a), (c)               | Yes — small cleanup         |
| 5  | File input lacks accessible label, test uses `container.querySelector`     | Architecture / Testability | Medium | (a), (c)               | Yes — fixes a test query    |
| 6  | `userEvent.setup()` repeated per test                                      | Idiom                  | Low      | (b)                    | Yes — helper update         |
| 7  | `renderWithProviders` returns `queryClient` but no test uses it            | DRY / API design       | Low      | (c)                    | Polish — comment or prune   |
| 8  | Empty-state assertion `>= 1` hides the actual count                        | Test correctness       | Low      | (a)                    | Yes — one-line fix          |
| 9  | No error-path tests for HomePage or UploadPage                             | Coverage gap           | Medium   | (d)                    | Yes — add to existing files |
| 10 | `vitest.config.ts` missing `clearMocks` / `restoreMocks`                   | Idiom / DRY            | Low      | (b)                    | Yes — config tweak          |
| 11 | Default `pool: 'threads'` risks jsdom isolation issues                     | Robustness             | Low      | (b)                    | Yes — config tweak          |
| 12 | `MemoryRouter` is v6-style; v7-native is `createMemoryRouter`              | Idiom                  | Low      | (b)                    | Comment-only                |
| 13 | `axios` mock only covers default export                                    | Robustness             | Low      | (a)                    | Yes — small refactor        |
| 14 | `imagesApi.getImageUrl` encoding asymmetry untested                        | Coverage gap           | Low      | (d)                    | Defer to M7                 |

**Headline:** 14 findings — 2 High, 4 Medium, 8 Low. Top finding: **never-resolving promise in the HomePage loading test** (Finding #1) is a latent flake-source the moment the suite grows. Fix this first.

**Recommended fix order for `/critique-fix`:**
1. Findings 1, 4, 8, 10, 11 (mechanical, low risk, test infrastructure)
2. Findings 5, 6, 13 (small refactors with broad payoff)
3. Findings 2, 3, 9 (coverage additions — embed in existing test files)
4. Findings 7, 12, 14 (comments / defer to M7)

Total estimated changes: 6–7 files touched, ~80–120 net lines added.
