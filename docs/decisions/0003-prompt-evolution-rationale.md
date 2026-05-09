# 0003. Prompts are versioned in the database and evolve from rejection feedback

**Status:** Accepted
**Date:** 2026-05-09

## Context

flashcardGenerator's card quality is dominated by the quality of the generation prompt. A prompt that works well for one type of document (e.g., a textbook chapter) may produce poor cards for another (e.g., a paper). The user is the only one who can judge "good card" vs "bad card" — they accept, reject (with a typed reason: `unclear`, `incorrect`, `irrelevant`, `formatting`), or edit each card during review.

Two design questions arise:

1. **Where does the prompt live?** Options: a string constant in `config/prompts.py`, a row in the database, an external file mounted at runtime.
2. **How does the prompt improve over time?** Options: hand-edited by maintainers, auto-mutated each session, suggested by the system but applied by the user.

There's a third question that follows: how do we keep historical sessions reproducible — i.e., when a user looks at a session from three months ago, can we know which prompt generated those cards?

## Decision

**Prompts are stored as rows in `prompt_versions`.** The seed prompts in `config/prompts.py` are inserted at first startup by `seed_initial_prompts()`. Subsequent versions are written to the database, never to source files. Each version has `is_active`, `parent_version_id` (linking to its predecessor), and aggregate counters (`total_cards_generated`, `approved_cards`, `rejected_cards`, `approval_rate`). A `Session` row carries `prompt_version_id` — the version that was active when that session was created.

**Evolution is suggestion-driven, not auto-applied.** When the user finalizes a session, `prompt_evolution_service.analyze_session_and_generate_suggestion` runs as a background task. It:

1. Loads all rejected and edited cards for the session.
2. Counts rejection types (`Counter` by `rejection_type`) and groups reasons.
3. Asks the LLM (via `_generate_prompt_improvement`) to propose a revised system prompt and user-prompt template, with reasoning.
4. Writes a `PromptSuggestion` row with `status='pending'`. Does **not** modify the active prompt.

The user reviews pending suggestions on `PromptsPage.tsx`. Approving a suggestion (`POST /prompts/suggestions/{id}/approve`) marks the old version inactive, inserts a new `PromptVersion` row with `is_active=true` and `parent_version_id` pointing to the old one, and marks the suggestion approved. Future sessions use the new active prompt; historical sessions still reference their original version.

## Consequences

**Positive:**

- **Auditable evolution.** Every prompt change is a row with a parent link and a timestamp. The history is queryable and the lineage of edits is preserved.
- **Reproducibility.** A finalized session can always be linked back to the prompt that generated it via `Session.prompt_version_id`.
- **Per-prompt analytics.** `approval_rate` per version makes it possible to see which prompts produced cards users actually kept. The `GET /prompts/analytics` endpoint surfaces this.
- **Human in the loop.** Users approve suggestions explicitly. The system never silently rewrites its own prompt — important because a bad LLM-generated suggestion could otherwise degrade output quality across all future sessions.
- **Feedback typing.** The `unclear` / `incorrect` / `irrelevant` / `formatting` rejection categories give the meta-prompt structured input rather than a wall of free-text reasons.

**Negative:**

- **Suggestions can be wrong.** The LLM-generated prompt rewrite might be worse than the current prompt. There is no automated A/B test to validate a suggestion against held-out cards before approval. The user takes the responsibility.
- **No automatic rollback.** If an approved suggestion turns out to be worse, the user has to manually approve a different one or roll back to a previous `is_active=true` version. The `prompts/history` endpoint shows the lineage but no UI surfaces a one-click revert.
- **Source-of-truth tension.** `config/prompts.py` is the seed file but is *not* authoritative once the database has been initialized. A maintainer who edits `config/prompts.py` to "improve the prompt" will see no effect — the seeds are only used on first run. This trips up new contributors and is documented in `learning-docs/`.
- **Storage and audit cost grows.** Every approved suggestion creates a new row; every finalized session creates a `PromptSuggestion`. For a single-user app this is fine, but a multi-tenant version would need a retention policy.

**Out of scope today, deferred:**

- Automatic A/B evaluation of a suggested prompt against the current one before approval (e.g., re-run a held-out session with both prompts and compare approval rates).
- Per-document-type prompts (different prompts for textbooks vs papers vs slides). Today there's one active generation prompt across all source types except markdown, which has its own `MARKDOWN_GENERATION_PROMPT`.
- Cross-session learning: a suggestion currently uses only one session's rejections. Aggregating rejection patterns across sessions would yield a more robust suggestion.

## References

- `backend/db/models.py` — `PromptVersion`, `PromptSuggestion`, `CardRejection`.
- `backend/services/prompt_evolution_service.py` — full feedback loop.
- `backend/services/prompt_service.py` — version management and metrics updates.
- `backend/api/v1/prompts.py` — suggestion review endpoints.
- `config/prompts.py` — seed prompts.
- [FLOW.md](../../FLOW.md) § Prompt-evolution feedback loop — sequence diagram of the full cycle.
- ROADMAP § "Elevate: Prompt evolution validation" — automatic A/B evaluation of suggestions.
