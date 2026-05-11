// Shared error-message extraction for axios-shaped errors.
//
// FastAPI emits validation + business errors via `HTTPException(detail=...)`,
// which axios surfaces at `err.response.data.detail`. The three RAG-axis
// pages (ExplainPanel JSON fallback, AskLibraryPage JSON fallback,
// RelatedPapersChip) all need the same fallback ladder:
//
//   1. Prefer axios's structured `response.data.detail` (server-side message).
//   2. Fall back to `Error.message` (transport-layer error).
//   3. Default to a user-friendly generic.
//
// Extracted in R4 simplify-pass: each page used to define its own
// private copy. One copy, one update site.

export function getErrorMessage(
  err: unknown,
  fallback = 'Something went wrong. Please try again.',
): string {
  const maybeAxios = err as
    | { response?: { data?: { detail?: string } } }
    | undefined;
  const detail = maybeAxios?.response?.data?.detail;
  if (typeof detail === 'string' && detail.length > 0) {
    return detail;
  }
  if (err instanceof Error && err.message) {
    return err.message;
  }
  return fallback;
}
