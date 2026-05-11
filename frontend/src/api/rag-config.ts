// RAG tuning knobs — single source of truth on the frontend.
//
// Extracted per CRITIQUE-r3.md #14 so the values aren't scattered as
// magic literals across ExplainPanel + AskLibraryPage + RelatedPapersChip.
// Mirrors backend/services/rag_constants.py:
//   - TOP_K_EXPLAIN          ↔  DEFAULT_TOP_K_SINGLE_PAPER (3)
//   - TOP_K_ASK_LIBRARY      ↔  DEFAULT_TOP_K_CROSS_LIBRARY (8)
//   - TOP_K_RELATED_PAPERS   ↔  default `top_k` for /papers/related (3)
//
// Backend defaults are the source of truth — the route layer resolves
// them server-side when the client omits `top_k`. These frontend
// constants exist so the UI sends explicit, auditable values rather
// than depending on the server's default. If the two ever drift, the
// frontend's send-explicit posture surfaces the regression in tests.

export const TOP_K_EXPLAIN = 3;
export const TOP_K_ASK_LIBRARY = 8;
export const TOP_K_RELATED_PAPERS = 3;
