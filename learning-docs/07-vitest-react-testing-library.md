# 07 — Vitest and React Testing Library for the Frontend

M6 of `ROADMAP.md` adds a frontend test runner from scratch — currently the React app has no tests, no jest, no vitest. Vitest is the natural fit because the app uses Vite. This doc walks you through installing vitest + React Testing Library + jest-dom, configuring it, and writing the three smoke tests M6 calls for.

---

## Why this matters

Without tests, splitting `ReviewPage.tsx` (604 lines) in M7 is dangerous. With three smoke tests covering HomePage, UploadPage, and the API client, every later refactor has a safety net. Vitest is fast enough (< 1s startup, hot-reloading watch mode) that "run the tests" is not a context-switch.

The signal you've internalized this: when you change a component, you watch the test runner pulse green/red as you save, like a compiler.

---

## Concept 1: vitest is jest-compatible, vite-native

Vitest's API mirrors Jest's almost exactly: `describe`, `it`/`test`, `expect`, `vi.fn()` (instead of `jest.fn()`), `vi.mock()` (instead of `jest.mock()`). If you know Jest, you know vitest's syntax.

What's different:
- Configuration lives in `vitest.config.ts` (or extends `vite.config.ts`), not `jest.config.js`.
- It uses Vite's transform pipeline — TypeScript and JSX work without Babel.
- Hot module reload via watch mode is faster than Jest's because it shares Vite's dev server.

---

## Concept 2: install the four packages

```bash
cd frontend
npm install --save-dev vitest @testing-library/react @testing-library/jest-dom @testing-library/user-event jsdom
```

What each does:
- **`vitest`** — test runner.
- **`@testing-library/react`** — `render(<Component />)`, `screen.getByText(...)`, etc.
- **`@testing-library/jest-dom`** — adds DOM-aware assertions like `expect(el).toBeInTheDocument()`, `expect(el).toBeVisible()`.
- **`@testing-library/user-event`** — simulates real user interactions (click, type) more accurately than the lower-level `fireEvent`.
- **`jsdom`** — a Node-side DOM implementation; vitest needs an environment to run React in (alternative: `happy-dom`, faster but less compatible).

Add a `test` script to `package.json`:

```json
{
  "scripts": {
    "dev": "vite",
    "build": "tsc -b && vite build",
    "test": "vitest"
  }
}
```

---

## Concept 3: configure vitest

`frontend/vitest.config.ts`:

```typescript
import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  test: {
    environment: 'jsdom',
    globals: true,                       // so describe/it/expect are global
    setupFiles: './src/setupTests.ts',
    css: false,                          // skip CSS parsing in tests
  },
});
```

The `globals: true` flag lets you write `describe`, `it`, `expect` without importing them in every file (jest behavior). If you prefer explicit imports, remove this and `import { describe, it, expect } from 'vitest'` per file.

`frontend/src/setupTests.ts`:

```typescript
import '@testing-library/jest-dom/vitest';
```

This single import registers the jest-dom matchers (`toBeInTheDocument`, etc.) with vitest's `expect`.

If `globals: true` is set, also add this to `tsconfig.json`'s `compilerOptions.types`:

```json
{
  "compilerOptions": {
    "types": ["vitest/globals", "@testing-library/jest-dom"]
  }
}
```

So TypeScript stops complaining about `describe is not defined`.

---

## Concept 4: render + query + assert

The three-step pattern for every component test:

```typescript
import { render, screen } from '@testing-library/react';
import { describe, it, expect } from 'vitest';
import HomePage from '../HomePage';

describe('HomePage', () => {
  it('renders the title', () => {
    render(<HomePage />);
    const title = screen.getByText(/flashcard generator/i);
    expect(title).toBeInTheDocument();
  });
});
```

What happens:
1. `render(<HomePage />)` mounts the component into a jsdom container.
2. `screen.getByText(/flashcard generator/i)` queries the DOM for a node whose text matches the regex (case-insensitive). If no node matches, it throws a helpful error showing the rendered DOM.
3. `expect(...).toBeInTheDocument()` is the jest-dom assertion.

### The query-priority hierarchy

React Testing Library's philosophy: **find elements by what users see, not by implementation details.** The query priority:

1. `getByRole('button', { name: /submit/i })` — most preferred (mirrors accessibility tree)
2. `getByLabelText(/email/i)` — for form inputs with labels
3. `getByPlaceholderText('your name')` — when no label
4. `getByText(/click me/)` — for non-interactive text
5. `getByDisplayValue('current value')` — input with value
6. `getByTestId('checkout-button')` — last resort

Never `getByClassName` or `getByTagName` — those couple your tests to CSS and HTML structure that should be free to change.

### `getBy` vs `queryBy` vs `findBy`

| Prefix | If found | If not found | Use when |
|--------|----------|--------------|----------|
| `getBy*` | returns element | throws | element should exist now |
| `queryBy*` | returns element | returns null | asserting absence |
| `findBy*` | returns Promise<element> | rejects after timeout | async — element will appear |

Example absence:

```typescript
expect(screen.queryByText(/error/i)).not.toBeInTheDocument();
```

If you used `getByText` here, the test would throw before reaching the assertion.

---

## Concept 5: user interactions

For clicks and typing, prefer `@testing-library/user-event` over `fireEvent`. user-event simulates the full event sequence (mousedown, mouseup, click, focus, etc.) — closer to real browser behavior:

```typescript
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

it('updates input on type', async () => {
  const user = userEvent.setup();
  render(<input data-testid="search" />);
  const input = screen.getByTestId('search');
  await user.type(input, 'hello');
  expect(input).toHaveValue('hello');
});
```

Note `await user.type(...)` — it's async because typing simulates one keystroke per character with realistic timing. Tests that interact with React must `await` interactions or assertions can run before React flushes state updates.

---

## Concept 6: providers — wrapping components in their context

flashcardGenerator uses `react-query` and `react-router-dom`. Components depend on those contexts being present. If you `render(<UploadPage />)` directly, hooks like `useQueryClient()` throw.

The fix: a custom render that wraps in providers.

```typescript
// src/test-utils.tsx
import { render } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import type { ReactNode } from 'react';

export function renderWithProviders(ui: ReactNode, { route = '/' } = {}) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },  // avoid retry in tests
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[route]}>
        {ui}
      </MemoryRouter>
    </QueryClientProvider>
  );
}
```

Use:

```typescript
import { renderWithProviders } from '../../test-utils';
import ReviewPage from '../ReviewPage';

it('renders without crashing', () => {
  renderWithProviders(<ReviewPage />, { route: '/review/1' });
});
```

The `MemoryRouter` plus `initialEntries` simulates navigating to that route; useful when the component reads `useParams()`.

---

## Concept 7: mocking the API client

Tests should not hit a real backend. Mock the API module:

```typescript
// src/api/__tests__/client.test.ts
import { describe, it, expect, vi, beforeEach } from 'vitest';
import axios from 'axios';
import { sessionsApi } from '../client';

vi.mock('axios');
const mockedAxios = vi.mocked(axios);

describe('sessionsApi', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('uploads a PDF with the correct shape', async () => {
    mockedAxios.post.mockResolvedValueOnce({
      data: { id: 1, status: 'processing' },
    });

    const file = new File(['pdf content'], 'test.pdf', { type: 'application/pdf' });
    const result = await sessionsApi.upload(file, 'anthropic');

    expect(mockedAxios.post).toHaveBeenCalledWith(
      expect.stringMatching(/\/sessions\/?$/),
      expect.any(FormData),
      expect.objectContaining({
        headers: expect.objectContaining({ 'Content-Type': 'multipart/form-data' }),
      }),
    );
    expect(result.id).toBe(1);
  });
});
```

`vi.mock('axios')` auto-mocks the entire module. `vi.mocked(axios)` is a TypeScript helper giving full type-checking on the mock. `mockResolvedValueOnce` sets the next call's response without affecting subsequent calls.

For component tests, mock at the API-client module boundary instead:

```typescript
import { vi } from 'vitest';
vi.mock('../api/client', () => ({
  sessionsApi: {
    upload: vi.fn().mockResolvedValue({ id: 1, status: 'processing' }),
  },
}));
```

This is what M6 wants for the UploadPage test — verify the component calls `sessionsApi.upload` with the right args after the user picks a file.

---

## Putting it together: the three M6 smoke tests

### Test 1: HomePage renders

```typescript
// src/pages/__tests__/HomePage.test.tsx
import { describe, it, expect } from 'vitest';
import { screen } from '@testing-library/react';
import { renderWithProviders } from '../../test-utils';
import HomePage from '../HomePage';

describe('HomePage', () => {
  it('shows the upload CTA', () => {
    renderWithProviders(<HomePage />);
    expect(screen.getByRole('link', { name: /upload/i })).toBeInTheDocument();
  });

  it('shows the session list section', () => {
    renderWithProviders(<HomePage />);
    expect(screen.getByText(/recent sessions/i)).toBeInTheDocument();
  });
});
```

### Test 2: UploadPage simulates a file pick

```typescript
// src/pages/__tests__/UploadPage.test.tsx
import { describe, it, expect, vi } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '../../test-utils';
import UploadPage from '../UploadPage';

vi.mock('../../api/client', () => ({
  sessionsApi: {
    upload: vi.fn().mockResolvedValue({ id: 42, status: 'processing' }),
    getPdfPreview: vi.fn().mockResolvedValue({ pages: [] }),
  },
}));

describe('UploadPage', () => {
  it('enables generate button after file is selected', async () => {
    const user = userEvent.setup();
    renderWithProviders(<UploadPage />);

    const fileInput = screen.getByLabelText(/select.*pdf/i) as HTMLInputElement;
    const file = new File(['pdf'], 'test.pdf', { type: 'application/pdf' });
    await user.upload(fileInput, file);

    expect(fileInput.files?.[0]?.name).toBe('test.pdf');
  });
});
```

### Test 3: API client request shape

```typescript
// src/api/__tests__/client.test.ts
import { describe, it, expect, vi, beforeEach } from 'vitest';
import axios from 'axios';
import { sessionsApi } from '../client';

vi.mock('axios');

describe('sessionsApi', () => {
  beforeEach(() => vi.clearAllMocks());

  it('GET /sessions/{id}', async () => {
    vi.mocked(axios.get).mockResolvedValueOnce({ data: { id: 1, status: 'ready' } });
    const session = await sessionsApi.get(1);
    expect(axios.get).toHaveBeenCalledWith(expect.stringMatching(/\/sessions\/1$/));
    expect(session.status).toBe('ready');
  });
});
```

Skip the providers wrapper and any component using `useQueryClient` or `useNavigate` throws. Skip the `vi.mock('../../api/client')` and the test makes real HTTP requests, fails offline, and the M6 acceptance criterion ("no test makes a real network call") is violated.

### Running

```bash
cd frontend
npm test              # watch mode
npm test -- --run     # single run, exits with non-zero on failure
npm test -- --coverage # produces coverage report
```

In CI, `npm test -- --run` is what you want.

---

## Concept 8: testing async UI (loading states)

When a component fetches data, the initial render shows a spinner; only after the promise resolves does the data show.

```typescript
it('shows cards once loaded', async () => {
  vi.mocked(cardsApi.list).mockResolvedValueOnce([
    { id: 1, front: 'Q1', back: 'A1', status: 'pending' },
  ]);
  renderWithProviders(<ReviewPage />);

  // Initial state: spinner
  expect(screen.getByText(/loading/i)).toBeInTheDocument();

  // After fetch resolves
  expect(await screen.findByText('Q1')).toBeInTheDocument();
  expect(screen.queryByText(/loading/i)).not.toBeInTheDocument();
});
```

Key tools:
- `findBy*` — async query, retries until found or timeout (default 1s).
- `await waitFor(() => expect(...).toBe(...))` — explicit polling on any condition.

Not awaiting async UI assertions is the #1 source of flaky React tests.

---

## Common Mistakes

- **Using `act()` warnings as a hint to wrap your test in `act()`.** The right answer is almost always to `await user.type` / `await user.click` / `await screen.findBy*` — those handle act internally. Manual `act` is a code smell.
- **Querying by class name or ID.** `screen.getByText(/Submit/)` survives a refactor that renames `.btn-primary`; `container.querySelector('.btn-primary')` doesn't.
- **Forgetting `MemoryRouter` for tests of components using `useParams`/`useNavigate`.** Errors look like "Cannot destructure property of undefined" — opaque if you don't know the cause.
- **Mocking too deeply.** Mock at the API-client boundary, not at axios. The tests then survive a refactor from axios → fetch.
- **Sharing one `QueryClient` across tests.** Cache pollutes between tests. Construct a new one per test, with `retry: false`.
- **Testing `useEffect` side effects with synchronous assertions.** `useEffect` runs after render; you must `await` its observable consequences.
- **Snapshotting whole component trees.** Snapshots become noise as DOM evolves; nobody reads them; they encourage hitting "update snapshot" without thought. Prefer specific assertions.

---

## References

- Vitest docs: https://vitest.dev/guide/
- React Testing Library: https://testing-library.com/docs/react-testing-library/intro/
- Common mistakes: https://kentcdodds.com/blog/common-mistakes-with-react-testing-library
- jest-dom matchers: https://github.com/testing-library/jest-dom
- `@testing-library/user-event`: https://testing-library.com/docs/user-event/intro/

Source files this doc anticipates testing:

- `frontend/src/pages/HomePage.tsx`
- `frontend/src/pages/UploadPage.tsx`
- `frontend/src/api/client.ts`
- `frontend/src/pages/ReviewPage.tsx` (post-M7 split)
