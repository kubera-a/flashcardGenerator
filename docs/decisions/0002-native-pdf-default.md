# 0002. Native PDF mode is the default for Anthropic

**Status:** Accepted
**Date:** 2026-05-09

## Context

When the user uploads a PDF and selects Anthropic as the provider, flashcardGenerator can take one of two paths:

- **Native PDF:** the entire PDF is base64-encoded and sent as a `document` content block in the Anthropic Messages API. Claude renders the PDF internally and reasons about its visual structure (charts, tables, equations, multi-column layout, embedded images).
- **Text extraction:** `PDFProcessor` parses the PDF with pdfminer.six/PyPDF2, breaks the result into ~12,000-character chunks, and pastes each chunk into the user prompt as plain text.

Anthropic's PDF support has hard limits — currently 100 pages and 32MB per request. Beyond those, native PDF is not an option. Within those limits, both paths produce cards, but their quality differs significantly for visually rich documents.

The choice has to be made per-session because the user knows their PDF (a slide deck of bullet points has no need for native PDF; a chapter on Bayesian networks heavy on diagrams desperately needs it).

## Decision

When a PDF session is started with provider Anthropic, native PDF mode is the default. The session metadata field `pdf_metadata.use_native_pdf` defaults to `True`; the upload UI exposes a toggle so the user can opt out, and the start-generation route reads `request.use_native_pdf` from the request body.

For OpenAI sessions, native PDF is unreachable — `LLMInterface.supports_native_pdf()` returns `False` for OpenAI, and the `if use_native_pdf and llm.supports_native_pdf()` check in `process_pdf_and_generate_cards` falls through to text extraction unconditionally.

When the PDF exceeds Anthropic's limits, the application currently does not auto-fall-back; the call would fail at the Anthropic API. Pre-upload validation is on the M2/M3 punch list.

## Consequences

**Positive:**

- The default works well for the most common use case: a chapter or paper of fewer than 100 pages, with diagrams and tables. Card quality is meaningfully higher than the text-extraction fallback because Claude sees the layout.
- Page selection (`selected_pages`) at the upload level lets the user trim a longer PDF down before generation, keeping native PDF reachable.
- The toggle is exposed to users who want cheaper text-only runs or who want to compare generated cards across the two paths to evaluate prompts.
- Implementation cost is low: one capability check, one branch, two code paths that already had to exist (text extraction was the only path before native PDF was added).

**Negative:**

- Native PDF is more expensive per page than text extraction. A user who uploads a 50-page text-only PDF pays meaningfully more than they would with `use_native_pdf=False`. The default optimizes for quality, not cost.
- The `selected_pages` parameter is currently a no-op in the native PDF path — Claude sees the entire PDF regardless. The user can shrink the PDF by extracting a subset (this is what `pdf_service.extract_pages` and `encode_pdf_pages_to_base64` do for the upload-with-pages flow), but the simpler "just send selected page indices" optimization isn't implemented. Documented in `learning-docs/02-two-ingestion-paths.md`.
- Documents over Anthropic's limits raise an error mid-background-task, marking the session `FAILED`. There is no graceful "this is too big, do you want to fall back to text extraction?" UX.
- A future provider that supports document input differently (e.g., Gemini's file API) won't fit the same toggle UI without a more granular capability concept.

**Out of scope today, deferred to ROADMAP entries:**

- Pre-upload size validation that turns "too big" into a 400 with a helpful message rather than a background-task failure.
- True page-subset transmission in native PDF mode (extracting selected pages into a temporary PDF and sending that — already partially implemented via `pdf_service.encode_pdf_pages_to_base64`).
- Cost-aware default: choose native PDF only when the PDF is image-heavy, by sampling the PDF first.

## References

- `modules/llm_interface.py` — `_call_anthropic_with_pdf`, `supports_native_pdf`.
- `backend/services/session_service.py` — `process_pdf_and_generate_cards` dispatch, `_process_with_native_pdf`.
- `backend/services/pdf_service.py:228-313` — `extract_pages` and `encode_pdf_pages_to_base64` for the page-subset preparation.
- `learning-docs/02-two-ingestion-paths.md` — Path A vs Path B detail.
- Anthropic PDF support docs: <https://docs.anthropic.com/en/docs/build-with-claude/pdf-support>.
