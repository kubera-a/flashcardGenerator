// Shared error-message extraction for axios-shaped errors.
//
// FastAPI emits validation + business errors via `HTTPException(detail=...)`,
// which axios surfaces at `err.response.data.detail`. The three RAG-axis
// pages (ExplainPanel JSON fallback, AskLibraryPage JSON fallback,
// RelatedPapersChip) all need the same fallback ladder:
//
//   1. Prefer axios's structured `response.data.detail` (server-side message).
//   2. For non-axios errors, surface `Error.message` (a real domain error
//      thrown by user code — e.g., a custom Error in a mutationFn).
//   3. For axios transport errors WITHOUT a parseable `detail` (e.g., a
//      502 with an HTML proxy page, a Network Error), use the page-
//      specific `fallback`. Axios's `err.message` in that case is
//      "Request failed with status code 502" / "Network Error" — true
//      but unactionable for end users; the caller-provided fallback
//      ("Failed to find related papers. Please try again.") is the
//      user-facing copy the calling page actually designed.
//
// CRITIQUE-r4 #4 — before this fix the ladder silently surfaced axios's
// transport message because `err instanceof Error` was true for axios
// errors, so the per-page fallback never fired in production. The
// extracted helper preserves that bug across three callers; this fix
// is what made the simplify pass safe.
//
// Extracted in R4 simplify-pass: each page used to define its own
// private copy. One copy, one update site.

export function getErrorMessage(
  err: unknown,
  fallback = 'Something went wrong. Please try again.',
): string {
  const maybeAxios = err as
    | {
        isAxiosError?: boolean;
        response?: { data?: { detail?: string } };
      }
    | undefined;
  const detail = maybeAxios?.response?.data?.detail;
  if (typeof detail === 'string' && detail.length > 0) {
    return detail;
  }
  // CRITIQUE-r4 #4 — axios errors with no parseable `detail` should
  // surface the page-specific fallback, NOT axios's transport-layer
  // `err.message` ("Request failed with status code 502" / "Network
  // Error"). Non-axios errors with a real `.message` (e.g., a user-
  // thrown Error in a mutationFn) still pass through.
  const isAxios = maybeAxios?.isAxiosError === true;
  if (!isAxios && err instanceof Error && err.message) {
    return err.message;
  }
  return fallback;
}
