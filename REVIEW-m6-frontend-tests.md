# M6: Frontend test scaffolding — Review

## Goal

Add a working frontend test runner (vitest + React Testing Library) and at
least three smoke tests for the React 19 + TanStack Query + axios stack,
so M7's `ReviewPage` split has a safety net.

## Files added / changed

| Path | Purpose |
|------|---------|
| `frontend/package.json` | Added `vitest`, `@testing-library/{react,jest-dom,user-event}`, `jsdom`, `@vitest/coverage-v8` to devDependencies; added `test`, `test:run`, `test:coverage` scripts. |
| `frontend/vitest.config.ts` | jsdom env, `globals: true`, setupFiles, v8 coverage with sensible includes/excludes. |
| `frontend/src/setupTests.ts` | Imports `@testing-library/jest-dom/vitest` so jest-dom matchers register with vitest's `expect`. |
| `frontend/src/test/render-with-providers.tsx` | Centralized `renderWithProviders` helper wrapping in `QueryClientProvider` (fresh per render, `retry: false`) + `MemoryRouter`. Exports `createTestQueryClient` for direct use. |
| `frontend/tsconfig.app.json` | Added `vitest/globals` and `@testing-library/jest-dom` to `compilerOptions.types` so global `describe`/`it`/`expect` and DOM matchers typecheck. |
| `frontend/src/api/__tests__/client.test.ts` | 7 tests across `sessionsApi` (5) and `cardsApi` (2) covering URL, method, payload shape. Uses `vi.hoisted` to build a single mock axios instance before `axios.create` is called at module load. |
| `frontend/src/pages/__tests__/HomePage.test.tsx` | 2 tests: loading state (pending promise) and empty-state render (resolved empty array). |
| `frontend/src/pages/__tests__/UploadPage.test.tsx` | 2 tests: initial render with disabled upload button, and post-file-select state with enabled upload button + filename visible. Uses `userEvent.upload` against the file input queried via `container.querySelector` (no associated label exists in the source). |
| `README.md` | Extended "Running tests" with a "Frontend tests" subsection covering `npm --prefix frontend test`, `test:run`, `test:coverage`, and a pointer to `render-with-providers.tsx` and `learning-docs/07`. |

Total: 11 tests across 3 files.

## Acceptance criteria status

| Criterion | Status |
|-----------|--------|
| `npm --prefix frontend test:run` passes | **Not verified in this session** — Node/npm not installed on the dev machine and the auto-mode classifier denied installing it. The test code is authored against vitest 2.x semantics; verification needs to run on a machine with Node 18+. |
| At least one API client / HomePage / UploadPage test | Yes — 7 / 2 / 2. |
| No real network calls | Yes — `axios` is mocked at the module level for `client.test.ts`; the page tests mock the entire `../../api/client` module so no axios call is even constructed. |

## Design decisions worth a second look

- **`vi.hoisted` in `client.test.ts`.** The `client` module calls
  `axios.create(...)` at top-level import, so the `axios` mock factory must
  return a stable instance object before the import runs. `vi.hoisted`
  is the documented vitest idiom for exactly this case. If a reviewer
  prefers, the alternative is `await import('../client')` after the mock,
  but mixing module-top-level await with hoisted mocks is murkier.

- **File-input lookup.** `UploadPage.tsx`'s `<input type="file">` has no
  associated `<label>`, so `getByLabelText` doesn't work. I used
  `container.querySelector('input[type="file"]')`. The robust fix —
  adding an accessible label to the file input — belongs in M7's
  frontend-polish scope, not here. The test is brittle to that input
  being moved, but the smoke value (file selection updates UI) is the
  point.

- **HomePage test only covers loading + empty states.** The "session
  with cards" branch needs fixture data shaped like `SessionWithStats`
  and a mocked `useNavigate`. Pinning that down is M7-territory
  (it's where the component will get split for testability).

- **`MemoryRouter` v7.** `react-router-dom` is on v7 in this repo. The
  `renderWithProviders` helper still uses `MemoryRouter` with
  `initialEntries`, which v7 supports. If v7 ever drops `MemoryRouter`,
  the helper is the one-line change point.

- **No coverage threshold.** `vitest.config.ts` configures the v8
  reporter but doesn't enforce a minimum. Setting one before all pages
  have tests would just produce CI noise.

## What this enables

- M7 (`ReviewPage` split) can now `npm run test:run` in CI / pre-commit
  to catch regressions during the refactor.
- The `render-with-providers` helper means new page tests in M7 are a
  single import + `renderWithProviders(<X />)`.

## Follow-ups (not in M6 scope)

- Add a label or `aria-label` to the `UploadPage` file input so the
  `getByLabelText(/.pdf|.zip/i)` query works.
- Add a `vitest.workspace.ts` or `setupFilesAfterEach` if any future
  test needs to clear `localStorage` / fetch mocks.
- A `ReviewPage` smoke test (skipped here per M6 scope; M7 will split
  that page first).
