# Critique: Milestone 6 — Frontend test scaffolding (Cycle 2)

Second pass after a `/critique-fix` cycle. Looking for issues the first pass missed AND issues introduced by the fixes.

Severity legend: **High** (broken build / failing test / silently wrong test), **Medium** (will bite within a milestone or two), **Low** (polish).

---

## Findings

### 1. **REGRESSION: `npm run build` is broken — wrong type used for axios.create config**

**Category:** Robustness — INTRODUCED BY CYCLE 1 FIX
**Reviewer:** (a) Test correctness, (b) vitest 2.x patterns
**Severity:** **High**

**What happened:**
In Cycle 1, Finding #3 added an `axios.create` config-assertion test in `client.test.ts`. The captured args were typed as `AxiosRequestConfig`:

```ts
import axios, { type AxiosRequestConfig } from 'axios';
let createCallArgs: AxiosRequestConfig | undefined;
```

But `axios.create` takes `CreateAxiosDefaults`, not `AxiosRequestConfig` — they share most fields but `headers` differs (`AxiosRequestConfig` allows headers per-request, `CreateAxiosDefaults` allows the per-method `HeadersDefaults` shape with `common`, `get`, `post`, etc.).

**Concrete failure:**
`npm --prefix frontend run build` — which runs `tsc -b && vite build` — fails with TS2322. CI / pre-commit hooks that gate on `npm run build` would now block.

**Why vitest didn't catch it:**
`vitest run` uses esbuild for transpilation and ignores TypeScript errors by design. The build is the strict-tsc path.

**The fix:**
Switch the type to `CreateAxiosDefaults`:

```ts
import axios, { type CreateAxiosDefaults } from 'axios';
let createCallArgs: CreateAxiosDefaults | undefined;
```

---

### 2. **No test for the dominant production upload path (`uploadPreview` → preview screen)**

**Category:** Coverage gap (first-pass miss)
**Reviewer:** (d) Coverage gaps
**Severity:** **Medium**

**What your code does:**
Cycle 1 added a happy-path test for the legacy `sessionsApi.upload` (Quick Generate button) but the dominant production flow uses `sessionsApi.uploadPreview` — clicking "Upload & Preview" sets `step` to `'preview'` and renders the page-selection grid. The "Quick Generate" button is a fallback. The 95% path of users is uncovered.

**The improvement:**
Add one test that mocks `uploadPreview` with a minimal `PDFPreviewResponse` and asserts the preview UI renders. ~15 lines in the existing `UploadPage.test.tsx`.

---

### 3. **`as unknown as Awaited<ReturnType<...>>` cast pattern is duplicated 4× across two files**

**Category:** Idiom / DRY
**Reviewer:** (c) Maintainability
**Severity:** **Low**

**What your code does:**
HomePage.test.tsx and UploadPage.test.tsx both use the cast pattern. Five total occurrences. Cause: axios returns `AxiosResponse<T>` which has more fields than just `data`, but tests only care about `data`.

**The improvement:**
Add a type helper to `render-with-providers.tsx`:

```ts
import type { AxiosResponse } from 'axios';

/** Minimal AxiosResponse stub for mocking — tests usually only care about `data`. */
export function mockAxiosResponse<T>(data: T): AxiosResponse<T> {
  return {
    data, status: 200, statusText: 'OK', headers: {},
    config: {} as AxiosResponse<T>['config'],
  };
}
```

---

### 4. **`useNavigate` mock duplicated in both page test files (forced by vitest semantics)**

**Category:** DRY
**Severity:** **Low** — comment-only
**Verdict:** `vi.mock` is hoisted per-file; the factory must stay in each file. The hoisted spy could be shared but it doesn't simplify enough to justify a new helper file. Document the pattern in JSDoc.

---

### 5. **Loading-state test resolution flow could be clearer**

**Severity:** **Low** — comment-only.
The `findByText` polling already flushes the microtask queue between attempts; not a bug.

---

### 6. **`mockReset: true` aggressive default**

**Severity:** **Low** — already documented in vitest.config comments. Not a finding.

---

### 7. **`createTestQueryClient` comment misleadingly claims to neutralize refetchInterval**

**Category:** Test correctness — INTRODUCED BY CYCLE 1 FIX
**Severity:** **Low**

**What your code does:**
The Cycle 1 docstring says `refetchInterval: false` "neutralizes background refetch behaviour that would otherwise re-call mocked queryFns after a test completes". But TanStack Query takes the most-specific value — HomePage's `refetchInterval: 5000` overrides the default. The comment is wrong; the actual safety net is `queryClient.clear()` in afterEach.

**The improvement:**
Update the docstring to reflect that component-level options win, and the cleanup is what really drops in-flight queries.

---

### 8. **`axios.create` test doesn't assert call count is exactly 1**

**Category:** Coverage gap
**Severity:** **Low**

A regression that re-creates the axios client (e.g., for a separate auth flow) wouldn't be caught. Add `expect(callCount).toBe(1)` — capture the count in beforeAll alongside the args.

---

### 9. **`clearMocks: true` + `mockReset: true` is redundant**

**Category:** Idiom — INTRODUCED BY CYCLE 1 FIX
**Severity:** **Low**

Per [vitest docs](https://vitest.dev/config/#mockreset), `mockReset` does everything `clearMocks` does plus reset implementations. Setting both is redundant. Drop `clearMocks: true`.

---

### 10. **`refetchOnMount: false` missing from createTestQueryClient**

**Category:** Test correctness — INTRODUCED BY CYCLE 1 FIX
**Severity:** **Low**

The other refetch options (`refetchOnWindowFocus`, `refetchOnReconnect`, `refetchInterval`) are all `false`. `refetchOnMount` was overlooked. Add it for consistency — supports a future seedQueries-driven test that wants to use cached data without a fetch.

---

### 11. **`seedQueries` is unused dead-code**

**Severity:** **Low** — defer to M7. Since no test uses it, leaving it is YAGNI; removing it now is also fine. Defer.

---

## Summary

| #  | Finding                                                                    | Severity | Introduced by Cycle 1?       | Action this cycle? |
|----|----------------------------------------------------------------------------|----------|------------------------------|--------------------|
| 1  | `tsc -b` build broken — wrong AxiosRequestConfig type                      | **High** | **YES**                      | **Fix**            |
| 2  | No test for `uploadPreview` (dominant production path)                     | Medium   | No (first-pass miss)         | Fix                |
| 3  | `as unknown as` casts duplicated — add helper                              | Low      | Partial                      | Fix                |
| 4  | `useNavigate` mock duplicated — vitest semantics                           | Low      | YES                          | Comment-only       |
| 5  | Loading test resolution clarity                                            | Low      | No                           | Comment-only       |
| 6  | `mockReset: true` aggressive default                                       | Low      | YES                          | No-op              |
| 7  | `createTestQueryClient` comment misleading                                 | Low      | YES                          | Fix comment        |
| 8  | `axios.create` test missing call-count assertion                           | Low      | No                           | Fix                |
| 9  | `clearMocks: true` + `mockReset: true` redundant                           | Low      | YES                          | Fix                |
| 10 | `refetchOnMount: false` missing                                            | Low      | YES                          | Fix                |
| 11 | `seedQueries` is unused                                                    | Low      | YES                          | Defer              |

**Headline:** 1 High (broken build), 1 Medium (coverage), 9 Low. **Cycle 1 shipped a TypeScript regression that breaks the build.** Several Cycle 1 fixes also have minor over-engineering (#7, #9, #10) — easy to clean up.

**Fix this cycle:** 1, 2, 3, 7, 8, 9, 10. Skip 4, 5, 6 (no-op / comment-only). Defer 11.
