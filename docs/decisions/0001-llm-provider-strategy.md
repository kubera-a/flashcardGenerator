# 0001. LLM provider strategy

**Status:** Accepted
**Date:** 2026-05-09

## Context

flashcardGenerator generates flashcards by sending document content to a Large Language Model. Two providers are in active use: OpenAI (GPT-4) and Anthropic (Claude). The two providers have meaningfully different surface areas:

- **Anthropic Messages API** accepts heterogeneous content blocks within a single user message — `document` blocks (a base64-encoded PDF), `image` blocks (a base64-encoded image), and `text` blocks. This enables the native PDF and markdown-with-images ingestion paths.
- **OpenAI Chat Completions API** accepts only string content per message in the version this codebase uses. Document understanding requires extracting text first.

The codebase needs to support both because:

- Different users have different API keys, latency budgets, and trust levels for the two providers.
- Some PDFs are heavy on diagrams and tables, where Anthropic's native PDF support produces meaningfully better cards. Other PDFs are mostly text, where OpenAI's price-per-token is competitive.
- A/B-comparing prompts across providers is part of the prompt-evolution loop's intended use.

## Decision

A single `LLMInterface` class (`modules/llm_interface.py`) wraps both SDKs behind a uniform set of methods (`generate_completion`, `generate_structured_output`, `generate_from_pdf`, `generate_structured_from_pdf`, `generate_structured_from_markdown`). Each public method dispatches to a private provider-specific method:

- `_call_openai` — OpenAI Chat Completions, text only.
- `_call_anthropic` — Anthropic Messages, text only.
- `_call_anthropic_with_pdf` — Anthropic Messages with a `document` content block.
- `_call_anthropic_with_images` — Anthropic Messages with `image` content blocks.

A capability check, `supports_native_pdf()`, returns `True` only for Anthropic. Callers (the services) check this before deciding whether to take the native PDF path or fall back to text extraction.

The provider is selected per session, stored on `sessions.llm_provider`, and passed to `LLMInterface(provider=...)` when the background task fires. The `config/settings.py` `LLM_CONFIG` dict holds per-provider defaults (model, temperature, max-tokens).

## Consequences

**Positive:**

- Users can A/B compare cards generated from the same PDF by two different providers, which is essential for evaluating prompt changes.
- Native PDF support is available where the provider offers it (Anthropic) without forcing OpenAI users into a degraded experience — they simply take the text-extraction path.
- Provider-specific quirks (Anthropic's content-block format, OpenAI's `chat.completions.create` shape) are confined to one file.

**Negative:**

- Provider quirks still leak: each `_call_*` method still has its own error branching and response-parsing path. M2 replaced the previous hand-rolled `time.sleep(5)` + recursive-call rate-limit handler with a shared `tenacity`-based retry decorator (`_RETRY_LLM` at `modules/llm_interface.py:53-68`) that wraps every `_call_*` method, bounds attempts to 5, and retries only on typed transient SDK exceptions. The remaining `_call_*`-per-shape duplication (PDF vs images vs plain text) is what the future provider-strategy work would address.
- The `supports_native_pdf()` capability check is a single bit. If a future provider supports images but not PDFs, or PDFs but not images, the abstraction breaks. This is acceptable today because the only two providers split cleanly: Anthropic supports both, OpenAI supports neither.
- JSON-fence-stripping logic was repeated three times (`generate_structured_*` methods each had their own); M2 collapsed them into the shared `_extract_json_from_response` helper.
- Adding a third provider (e.g., Gemini, local LLaMA) is invasive — it requires a new `_call_*` method, a new branch in `__init__`, and updating `supports_native_pdf` to be more granular. The current shape resists multi-provider growth past two.

**Out of scope today, deferred to ROADMAP "Elevate" entries:**

- A `Provider` protocol or strategy class that abstracts each provider behind the same interface and would let new providers slot in via composition rather than `if/elif` branching.
- Streaming responses (Anthropic and OpenAI both support it; the current code uses non-streaming for simplicity).
- Per-provider cost accounting via the SDKs' usage objects — useful but unrelated to functional correctness.

## References

- `modules/llm_interface.py` — implementation.
- `config/settings.py:57-68` — `LLM_CONFIG` per-provider defaults.
- `learning-docs/03-llm-interface-duplication-bug.md` — concept doc on the duplication that M2 will resolve.
- `learning-docs/09-llm-provider-abstraction-prompt-evolution-anki-export.md` — abstraction discussion for a future provider strategy.
- ROADMAP § Milestone 2 — the refactor that will tighten this abstraction without changing the dual-provider rationale.
