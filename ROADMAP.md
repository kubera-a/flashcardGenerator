# Roadmap: flashcardGenerator end-to-end improvement

## Goal

Bring the flashcardGenerator codebase to a maintainable, well-tested, well-documented state suitable for ongoing autonomous improvement. "Done" means:

- Architectural intent is captured in living documents (`ARCHITECTURE.md`, expanded `FLOW.md`, decision log) before any refactor touches code.
- `modules/llm_interface.py` is free of duplicated JSON-extraction logic and recursive rate-limit retries; it uses typed SDK exceptions and bounded exponential backoff.
- All model names, CORS origins, and timeouts flow through `config/settings.py`.
- Backend uses structured logging exclusively (no `print()`).
- One CLI entry point exists (CLI consolidation).
- Test coverage is around 80% for `LLMInterface`, backend services, and API routes; basic frontend tests exist.
- Each milestone is small enough to be implemented end-to-end by a single `/phased-plan-auto` session.

## Context

**Current state of repo (`main`, clean working tree):**

- Python 3.12+ FastAPI backend (`backend/`), React 19 + TypeScript + Vite frontend (`frontend/`).
- Core processing in `modules/`: `llm_interface.py` (~610 lines), `pdf_processor.py`, `markdown_processor.py`, `card_generation.py`, `anki_integration.py`, `anki_connect.py`, `pdf_image_extractor.py`.
- Backend services (`backend/services/`): `card_service.py`, `pdf_service.py`, `prompt_evolution_service.py`, `prompt_service.py`, `session_service.py` (867 lines — the biggest file in the project).
- Backend API routes (`backend/api/v1/`): `cards.py`, `sessions.py`, `export.py`, `images.py`, `prompts.py`.
- Two CLI entry points at root: `main.py` (33 lines, simple) and `cli.py` (135 lines, full-featured) — `main.py` is dead/duplicate.
- One test file: `tests/test_modules.py` covers `PDFProcessor`, `FlashCard`, partial `AnkiExporter`. Zero tests for `LLMInterface`, backend services, API routes, frontend.
- Frontend has `eslint` but no test runner (no vitest/jest).
- Documentation: `README.md` (good for users), `FLOW.md` (6 lines, only markdown→Anki path). No ARCHITECTURE, no decision log.

**Key constraints:**

- Do not regress runtime behavior — every refactor must be safety-net'd by tests written before the refactor (when feasible) or by manual verification (when no test surface exists yet).
- Must remain compatible with both Docker and local-dev workflows already documented in `README.md`.
- Refactors must keep `cli.py` interface, FastAPI routes, and frontend API contracts stable.

**Decisions made during decomposition:**

- Documentation milestone is first (M1) because every later refactor benefits from a written architectural reference, and writing docs forces a thorough re-read of the codebase, surfacing issues the current survey may have missed.
- LLM interface refactor (M2) precedes config centralization for model names (M3) because pulling models through settings is much cleaner against a deduplicated interface.
- CLI consolidation + backend logging (M4) is a small structural-cleanup milestone, low risk, sandwich-able anywhere but placed after the core refactors so it can adopt any helpers introduced.
- Test expansion (M5–M6) is split: backend Python tests first (M5), then frontend test scaffolding + basic tests (M6) since they need entirely separate tooling.
- Frontend polish (M7) is intentionally last and lightweight — the user has not flagged frontend issues beyond "no tests."

## Knowledge Map

### Foundation (learn before starting)

> **Gate:** This is an improvement project on an existing working codebase. There are no fresh-start conceptual prerequisites — the user has already built the system. The Foundation list is therefore short and serves as a refresher rather than a prerequisite gate. Mark each item when you're confident — not memorization, but you could explain it to someone else in your own words.

#### Checklist

- [x] **The current end-to-end flow** — You're ready when: you can list, in order, the steps from "user uploads a PDF" to "Anki CSV is downloaded," naming each module/service that runs each step.
- [x] **The two ingestion paths** — You're ready when: you can explain when the system uses native Anthropic PDF mode vs. text extraction, and when it uses the markdown-ZIP path vs. the PDF path.
- [x] **Why the LLM interface duplication is a real bug, not just smell** — You're ready when: you can explain in one sentence what could go wrong with the current recursive rate-limit retry under sustained 429s.

#### Concept details

<details>
<summary><strong>The current end-to-end flow</strong> — refresher needed because every refactor depends on knowing what runs where</summary>

**Why it's foundational:** Without an accurate mental model of the call graph (`UploadPage.tsx` → `POST /sessions` → `session_service.create_session` → `pdf_service.process_pdf_async` → `LLMInterface.generate_structured_from_pdf` → DB persist → `ReviewPage.tsx`), you can't safely move code between layers in M4 or design tests in M5.

**Key things to understand:**
- Backend startup lifecycle (`backend/main.py.lifespan`: init_db → seed_initial_prompts → recover_stuck_sessions).
- How sessions transition state (`PROCESSING` → `READY_FOR_REVIEW` → `FINALIZED`) and where each transition is written.
- The role of `prompt_evolution_service` — it runs at finalization and uses LLM feedback to suggest prompt updates.

**Resources:**
- `backend/services/session_service.py` (867 lines) — read end-to-end.
- `backend/api/v1/sessions.py` — see what HTTP-level shape each operation takes.
- `frontend/src/pages/UploadPage.tsx` and `ReviewPage.tsx` — confirm what the UI calls.

**Suggested approach:** Trace one full PDF upload through the code with a single hypothetical session ID in mind, jotting down the file:line at each step. Then do the same for a markdown-ZIP upload to see where the two paths diverge.
</details>

<details>
<summary><strong>The two ingestion paths</strong> — PDF (native or text-extracted) vs. markdown-ZIP-with-images</summary>

**Why it's foundational:** Documentation in M1 must accurately describe both, and tests in M5 need to exercise both — confusing them produces fictional docs and brittle tests.

**Key things to understand:**
- PDF path with Anthropic = native PDF (`_call_anthropic_with_pdf`); with OpenAI or fallback = `PDFProcessor` text extraction.
- Markdown-ZIP path = `MarkdownProcessor.process_zip` → `_call_anthropic_with_images`. Anthropic-only.
- `pdf_image_extractor.py` extracts figures from PDFs to send alongside.

**Resources:**
- `modules/llm_interface.py` lines 303–360 (PDF path branching) and 522–608 (markdown path).
- `FLOW.md` (current, will be expanded in M1).

**Suggested approach:** After reading, sketch the two flows side-by-side on paper before starting M1.
</details>

<details>
<summary><strong>Why the LLM interface duplication is a real bug, not just smell</strong> — bounded backoff is correctness, not style</summary>

**Why it's foundational:** M2's value is invisible if you treat duplication as cosmetic. Frame it as a reliability bug.

**Key things to understand:**
- Recursive retry with no max depth: under sustained 429s, the call stack grows until `RecursionError` or process death. Real outage risk.
- `str(e).lower()` rate-limit detection is fragile: SDK error messages drift, language locales can vary, and non-rate-limit errors with the substring "rate limit" in their text get incorrectly retried.
- Typed exceptions (`anthropic.RateLimitError`, `openai.RateLimitError`) are the supported, stable contract.

**Resources:**
- Anthropic SDK error types — pull via Context7 in M2.
- OpenAI SDK error types — pull via Context7 in M2.

**Suggested approach:** Glance at the four `except Exception` blocks in `llm_interface.py` lines 79, 111, 293, 512 and notice they all do the same wrong thing differently.
</details>

### Equip (just-in-time, per phase)

<details>
<summary><strong>Mermaid sequence/component diagrams</strong> — Milestone 1: visualizing flows in ARCHITECTURE.md / FLOW.md</summary>

**Phase:** M1 — Architectural documentation
**Why now:** Diagrams make the two ingestion paths comprehensible at a glance; learning Mermaid syntax earlier is wasted context, and learning it during M5 (testing) wouldn't help.

**Key things to learn:**
- `sequenceDiagram` syntax for request flows.
- `flowchart` syntax for module relationships.
- That GitHub renders Mermaid natively in `.md` files, so no tooling is needed.

**Resources:**
- [Mermaid sequence diagram docs](https://mermaid.js.org/syntax/sequenceDiagram.html)
- [Mermaid flowchart docs](https://mermaid.js.org/syntax/flowchart.html)
</details>

<details>
<summary><strong>Tenacity for bounded retry</strong> — Milestone 2: retry/backoff replacement in LLMInterface</summary>

**Phase:** M2 — LLM interface refactor
**Why now:** Replacing recursive retries with hand-rolled exponential backoff is fine, but `tenacity` (already battle-tested, used widely by the Python LLM community) gives jitter, max-attempts, retry-on-exception-type, and observability hooks for one decorator. Decide between hand-rolled + tested vs. `tenacity` during M2 design.

**Key things to learn:**
- `@retry(retry=retry_if_exception_type(...), wait=wait_exponential_jitter(...), stop=stop_after_attempt(N))`
- That tenacity is sync/async-compatible — useful if any code becomes async later.
- That hand-rolled backoff is fine for this scope (4 call sites, similar pattern); decide based on dependency hygiene preference.

**Resources:**
- [Tenacity docs](https://tenacity.readthedocs.io/) — pull via Context7 if adopting.
</details>

<details>
<summary><strong>pytest fixtures + httpx_mock / respx</strong> — Milestone 5: testing the LLM interface and backend services</summary>

**Phase:** M5 — Backend test coverage
**Why now:** You'll need to mock both SDK clients (`anthropic.Anthropic`, `openai.OpenAI`) and FastAPI dependency-overrides for service tests; learning these patterns up front in M5 is exactly when they pay off.

**Key things to learn:**
- `monkeypatch` / `MagicMock` for SDK clients (simpler than `httpx_mock` since the SDK calls don't go through `httpx` at the test layer if you mock the client directly).
- FastAPI's `app.dependency_overrides` for swapping DB sessions in route tests.
- `pytest.fixture(scope="function")` for fresh in-memory SQLite DBs per test.

**Resources:**
- [FastAPI testing docs](https://fastapi.tiangolo.com/tutorial/testing/)
- [pytest fixtures docs](https://docs.pytest.org/en/stable/explanation/fixtures.html)
</details>

<details>
<summary><strong>Vitest + React Testing Library</strong> — Milestone 6: frontend test scaffolding</summary>

**Phase:** M6 — Frontend test scaffolding
**Why now:** The frontend currently has no test runner. Vitest is the natural fit (Vite-native, fast, jest-compatible API). You need to learn it once, in M6.

**Key things to learn:**
- Adding vitest + `@testing-library/react` + `@testing-library/jest-dom` to `frontend/package.json`.
- A minimal `vitest.config.ts` (or vite.config additions) and a `setupTests.ts`.
- Testing a single component (e.g., `HomePage`) and a single API client function as proof-of-life.

**Resources:**
- [Vitest docs](https://vitest.dev/guide/)
- [React Testing Library](https://testing-library.com/docs/react-testing-library/intro/)
</details>

### Absorb (picked up by doing)

<details>
<summary><strong>The pain of changing 4 nearly-identical functions in lockstep</strong> — encountered while writing the M2 refactor plan</summary>

**Where you'll encounter it:** M2 — when you map out the duplication you're about to remove.
**What to notice:** After extracting the rate-limit-and-JSON-fence helpers, the diff for adding a new feature (e.g., a new model parameter) shrinks from 4 places to 1.

**Signs you're learning it:**
- You catch yourself wanting to hand-edit 4 `params.get("model", "...")` defaults and instead push them up to a config dict.
- The next time you add a method like `_call_anthropic_with_video`, you reach for the helper instead of copy-pasting.
</details>

<details>
<summary><strong>Test-driven refactor confidence</strong> — encountered in M5 when retroactively covering already-refactored code</summary>

**Where you'll encounter it:** M5 — writing tests against post-refactor `LLMInterface`.
**What to notice:** You may discover the M2 refactor introduced a regression (e.g., a typed-exception path that doesn't trigger). The tests find it. This is the cost of refactoring before testing — accept it as a known trade-off.

**Signs you're learning it:**
- You consider running the manual smoke test (`uv run python -m cli check-api --llm anthropic`) immediately after M2 lands, *before* M3, to catch obvious breakage early.
- You start to see why TDD adherents prefer "tests first."
</details>

### Elevate (appreciate after building)

<details>
<summary><strong>Provider-agnostic LLM abstraction (Strategy pattern)</strong> — after Milestone 2 · <code>naive-first</code></summary>

**After milestone:** M2 — LLM interface refactor.
**Strategy:** `naive-first` *(default — preserve current shape; this is an option to consider after M2)*.

**Naive approach:** Keep `LLMInterface` as one class with `if self.provider == "..."` branching, just deduplicated. This is what M2 will produce.
**Production approach:** Two classes (`OpenAIClient`, `AnthropicClient`) implementing a `BaseLLMClient` Protocol/ABC, registered via a factory or dispatch dict. Keeps `LLMInterface` as a thin facade or removes it entirely.
**Why it matters:** Once you add a third provider (Gemini, local Ollama, etc.) the if-elif chain triples. Strategy pattern keeps each provider's quirks isolated.

**The gap:**
- Today's `LLMInterface` mixes provider concerns; method names like `_call_anthropic_with_pdf` leak the abstraction.
- Adding a new provider touches every public method.

**How production solves it:**
- `Protocol` for the contract (`generate_completion`, `generate_structured`, `supports_native_pdf`).
- One concrete client per provider; `LLMInterface` becomes a tiny facade or factory.
- Capability flags (`supports_native_pdf`, `supports_images`) become class attributes, not method dispatch.

**Resources:**
- LangChain's `BaseChatModel` design — instructive but heavyweight.
- [Anthropic SDK Python repo](https://github.com/anthropics/anthropic-sdk-python) for typed-message patterns.

**Decision recorded:** Default `naive-first` — first dedupe (M2), then evaluate if M2's deduped form already feels clean enough. Defer Strategy pattern until a third provider is added.
</details>

<details>
<summary><strong>Pydantic Settings (BaseSettings)</strong> — after Milestone 3 · <code>naive-first</code></summary>

**After milestone:** M3 — Config centralization.
**Strategy:** `naive-first` *(default — keep `os.getenv` style; this is the production-grade improvement)*.

**Naive approach:** Continue with `os.getenv("FOO", "default")` in `config/settings.py`. M3 will use this.
**Production approach:** `pydantic_settings.BaseSettings` for typed, validated, environment-driven config with auto-`.env` loading and validation errors at startup.

**Why it matters:** Today, a typo in `.env` (e.g., `DEFAULT_LLM_PROVIDR=anthropic`) is silently ignored. With `BaseSettings`, missing or mistyped values fail at startup with a clear error.

**The gap:**
- No type validation — `MAX_TOKENS=abc` raises only when the LLM call is made.
- No discoverable schema — the only way to know what env vars matter is to grep for `os.getenv`.

**How production solves it:**
- `BaseSettings` declares every env var as a typed field; pydantic validates on import.
- Subclassing `BaseSettings` per concern (LLMSettings, BackendSettings) keeps the schema readable.

**Resources:**
- [Pydantic Settings docs](https://docs.pydantic.dev/latest/concepts/pydantic_settings/) — pull via Context7.

**Decision recorded:** Default `naive-first` — M3 keeps `os.getenv`. Adopt `BaseSettings` only if a future milestone shows config bugs are causing pain.
</details>

<details>
<summary><strong>structlog for structured backend logging</strong> — after Milestone 4 · <code>naive-first</code></summary>

**After milestone:** M4 — CLI consolidation + backend logging cleanup.
**Strategy:** `naive-first` *(default — stdlib `logging` is the M4 target)*.

**Naive approach:** Use stdlib `logging` with the existing `LOGGING_CONFIG` dict. M4 will do this.
**Production approach:** `structlog` produces JSON logs out of the box, integrates with `logging`, and gives context-binding (`log.bind(session_id=..., request_id=...)`) so every log line in a request carries the trace context.

**Why it matters:** Once you operate this in production (or with multiple sessions), grepping `logs/app.log` becomes painful. JSON logs + context binding turn debugging from minutes to seconds.

**The gap:**
- Stdlib `logging` makes string interpolation easy and structured fields hard.
- Correlating logs across one session means manually splicing on session ID strings.

**How production solves it:**
- `structlog.contextvars.bind_contextvars(session_id=...)` propagates context through async boundaries.
- JSON renderer for production, console renderer for dev.

**Resources:**
- [structlog docs](https://www.structlog.org/)

**Decision recorded:** Default `naive-first` — M4 uses stdlib `logging`. Adopt `structlog` if/when log debugging becomes a bottleneck.
</details>

## Milestones

### Milestone 1: Capture architectural intent in living documents

- **Goal:** Every contributor (human or autonomous) can read three documents and form an accurate mental model of how the system works and why.
- **Delivers:**
  - `ARCHITECTURE.md` at repo root: module/service/route map, data flow, persistence boundaries, ingress points (CLI, web, AnkiConnect), with at least one Mermaid component diagram.
  - Expanded `FLOW.md`: both ingestion paths (PDF native, PDF text-extracted, markdown-ZIP-with-images), session lifecycle, prompt-evolution feedback loop, with at least one Mermaid sequence diagram.
  - `docs/decisions/` directory with `0001-llm-provider-strategy.md`, `0002-native-pdf-default.md`, `0003-prompt-evolution-rationale.md`, `0004-frontend-stack.md` (lightweight ADRs, ~1 page each).
  - `README.md` updated to link the three new documents under a new "Documentation" section.
- **Key challenges:**
  - Reading enough of `session_service.py` (867 lines) to describe its behavior accurately without overstating coherence.
  - Mermaid syntax for sequence diagrams (Equip item).
- **Acceptance criteria:**
  - [ ] `ARCHITECTURE.md` exists and references every directory at the project root with a one-paragraph description.
  - [ ] `FLOW.md` documents PDF-native, PDF-text-extracted, and markdown-ZIP paths with sequence diagrams.
  - [ ] At least 4 ADRs exist in `docs/decisions/` covering provider choice, native PDF, prompt evolution, frontend stack.
  - [ ] `README.md` links the new docs under a "Documentation" section.
  - [ ] No code is changed in this milestone.
- **Enables:** Every later milestone refactors against a written spec instead of an implicit one — fewer regressions, easier review.

### Milestone 2: Refactor `modules/llm_interface.py`

- **Goal:** Eliminate duplication and replace recursive rate-limit retries with bounded exponential backoff using typed SDK exceptions.
- **Delivers:**
  - A single `_extract_json_from_response(response: str) -> dict` helper used by all three `generate_structured_*` methods.
  - A `_with_retry(callable, *, max_attempts, base_delay, max_delay)` helper (or `tenacity` decorator — decide during plan), used by all four `_call_*` methods.
  - Replacement of `except Exception` + `str(e).lower()` checks with `except (anthropic.RateLimitError, openai.RateLimitError)`.
  - Removal of the inline `from modules.pdf_processor import PDFProcessor` in `generate_from_pdf` (move to top-level import; if a true circular import exists, restructure or use TYPE_CHECKING).
  - Manual smoke test pass: `uv run python -m cli check-api --llm anthropic` and `--llm openai` both succeed.
- **Key challenges:**
  - Verifying the circular import is real or imagined — may just need a top-level import.
  - Choosing tenacity vs hand-rolled (Equip item).
  - Preserving exact behavior of the JSON-fence-stripping (the existing logic uses `split("```json")[1]` which silently breaks if the literal `\`\`\`json` appears more than once — decide whether to preserve buggy behavior or fix it; recommended: fix and document in the commit message).
- **Acceptance criteria:**
  - [ ] No `except Exception` blocks remain in `_call_*` methods; only typed exceptions are caught.
  - [ ] No method recursively calls itself for retry.
  - [ ] JSON-extraction logic exists in exactly one place.
  - [ ] No inline imports remain in `llm_interface.py`.
  - [ ] CLI smoke test (`check-api`) passes for both providers.
  - [ ] `ruff check` passes on `modules/llm_interface.py`.
- **Enables:** M3 can now centralize model names cleanly; M5 has a sane surface to test.

### Milestone 3: Centralize configuration through `config/settings.py`

- **Goal:** No magic strings for models, CORS origins, or timeouts outside `config/settings.py`.
- **Delivers:**
  - `LLM_CONFIG` extended with default model per provider; all `params.get("model", "gpt-4")`-style fallbacks in `llm_interface.py` removed.
  - New `BACKEND_CONFIG` (or similar) section in `settings.py` with: `CORS_ALLOWED_ORIGINS` (env-driven, comma-separated, with sensible default), `LLM_REQUEST_TIMEOUT_SECONDS`, `LLM_CONNECT_TIMEOUT_SECONDS`.
  - `backend/main.py` reads CORS origins from settings.
  - `llm_interface.py` reads timeouts from settings.
  - `.env.template` updated with new env-driven variables, documented inline.
- **Key challenges:**
  - Preserving Docker-compose's `host.docker.internal` AnkiConnect URL behavior (already env-driven — verify M3 doesn't regress it).
  - Choosing whether to introduce `pydantic_settings` (Elevate item — default `naive-first` says no).
- **Acceptance criteria:**
  - [ ] Searching the project for the literal strings `gpt-4`, `claude-3-opus-20240229`, `claude-sonnet-4-5-20250514` returns matches only in `config/settings.py`, tests, and docs.
  - [ ] CORS origins list in `backend/main.py` is loaded from settings.
  - [ ] `httpx.Timeout(...)` in `llm_interface.py` reads from settings.
  - [ ] `.env.template` documents every relevant env var.
  - [ ] CLI smoke test still passes.
- **Enables:** M5 tests can override config cleanly via env vars / monkeypatch; M4 logging picks up CORS-origin changes if needed.

### Milestone 4: CLI consolidation, backend logging, structural cleanup

- **Goal:** One CLI entry point; zero `print()` calls in backend; backend/modules boundary is documented and respected.
- **Delivers:**
  - `main.py` (root) deleted; if anything in it is unique, ported to `cli.py`.
  - `recover_stuck_sessions` in `backend/main.py` uses `logger.info`/`logger.warning`.
  - The 5 migration `print()` calls in `backend/db/database.py` replaced with `logger.info`.
  - `backend/main.py` configures logging via `LOGGING_CONFIG` from `config/settings.py` at app startup (currently it doesn't appear to be loaded).
  - `ARCHITECTURE.md` updated with a short "module boundaries" rule: `modules/` = pure processing (no FastAPI imports); `backend/` = HTTP/persistence/orchestration. Audit and document any current violations (don't necessarily fix them — just document).
- **Key challenges:**
  - Ensuring nothing imports from `main.py` (root) before deleting it (`grep -rn "from main"`).
  - Logging config wiring — current `LOGGING_CONFIG` may not auto-apply in FastAPI startup.
- **Acceptance criteria:**
  - [ ] `main.py` at repo root no longer exists; `cli.py` is the single entry point.
  - [ ] `grep -rn "print(" backend/ modules/ utils/` returns zero hits.
  - [ ] Backend logs go to both stdout and `logs/app.log` per `LOGGING_CONFIG`.
  - [ ] Manual run: `uv run uvicorn backend.main:app --reload` shows logger output (not bare prints) for stuck-session recovery.
  - [ ] `ARCHITECTURE.md` has a "Module boundaries" subsection.
- **Enables:** M5 tests run against a backend that logs predictably; one CLI surface to test.

### Milestone 5: Backend test coverage to ~80%

- **Goal:** `LLMInterface`, all backend services, and all API routes have automated tests; CI-runnable via `uv run pytest`.
- **Delivers:**
  - `tests/conftest.py` with shared fixtures: in-memory SQLite, FastAPI `TestClient`, mock LLM clients (anthropic + openai).
  - `tests/test_llm_interface.py` — covers retry/backoff, typed-exception handling, JSON-fence extraction, native PDF branch selection, markdown-with-images path. Uses mocks; no real API calls.
  - `tests/services/test_card_service.py`, `test_pdf_service.py`, `test_session_service.py` (this one is the largest), `test_prompt_evolution_service.py`, `test_prompt_service.py`.
  - `tests/api/test_sessions.py`, `test_cards.py`, `test_export.py`, `test_images.py`, `test_prompts.py` — using `TestClient` with dependency overrides.
  - `pyproject.toml` updated: pytest config (test paths, asyncio mode if needed), coverage tool (`pytest-cov`), threshold marker.
  - `README.md` — add a "Running tests" section.
- **Key challenges:**
  - `session_service.py` is 867 lines and has many code paths — pragmatic coverage will skip the deepest error branches; document what's intentionally untested.
  - Mocking the SDK clients faithfully (Equip item).
  - File-system tests for upload/export — use `tmp_path` fixture.
- **Acceptance criteria:**
  - [ ] `uv run pytest` passes with at least 80% line coverage on `modules/llm_interface.py`, `backend/services/`, and `backend/api/v1/`.
  - [ ] At least one happy-path and one error-path test for each backend route handler.
  - [ ] At least one test for each `_call_*` method in `LLMInterface` that exercises rate-limit-then-success.
  - [ ] No test makes a real network call (verified by running offline).
- **Enables:** M6 frontend tests can call the backend confidently; future refactors are safety-netted.

### Milestone 6: Frontend test scaffolding + smoke tests

- **Goal:** Frontend has a working test runner and at least 3 component-level smoke tests.
- **Delivers:**
  - `frontend/package.json` updated: `vitest`, `@testing-library/react`, `@testing-library/jest-dom`, `@testing-library/user-event`, `jsdom` added to devDependencies; `test` script added.
  - `frontend/vitest.config.ts` and `frontend/src/setupTests.ts`.
  - `frontend/src/api/__tests__/client.test.ts` — mocks `axios`, verifies request shapes for at least 2 endpoints.
  - `frontend/src/pages/__tests__/HomePage.test.tsx` — renders, asserts visible elements.
  - `frontend/src/pages/__tests__/UploadPage.test.tsx` — renders, simulates a file selection, asserts UI state.
  - `README.md` — add `npm test` to the Running tests section.
- **Key challenges:**
  - First-time vitest setup with React 19 (Equip item).
  - `react-query` and `react-router-dom` providers in test wrappers.
- **Acceptance criteria:**
  - [ ] `npm --prefix frontend test` runs and passes.
  - [ ] At least one API client test, one HomePage test, one UploadPage test.
  - [ ] No test makes a real network call.
- **Enables:** Frontend can evolve safely; M7 polish work is safety-netted.

### Milestone 7: Frontend polish (lightweight)

- **Goal:** Frontend has consistent error handling and the largest component is split into manageable pieces. Scope deliberately small.
- **Delivers:**
  - `ReviewPage.tsx` (604 lines) split into 2–3 sub-components (e.g., `CardList`, `CardEditor`, `ReviewHeader`) — each in its own file under `frontend/src/pages/review/`.
  - A shared `ErrorBoundary` component wrapping the router.
  - Toast or inline error display for failed API calls (one consistent pattern), replacing any current ad-hoc `alert()` or silent failures.
  - Smoke test added in M6 covers at least the new ReviewPage sub-components.
- **Key challenges:**
  - Splitting a 604-line component without regressing behavior — lean heavily on M6's tests.
  - Deciding the error-display pattern (toast lib vs custom).
- **Acceptance criteria:**
  - [ ] No file under `frontend/src/pages/` exceeds 350 lines.
  - [ ] All API failure paths surface a visible error to the user.
  - [ ] M6 tests still pass after the split.
- **Enables:** Codebase is in the maintainable, well-tested, well-documented state described in the goal.

## Status

| Milestone | Status | Notes |
|-----------|--------|-------|
| 1. Architectural documentation | Complete (`a6cb0d5`) | ARCHITECTURE/FLOW/ADRs/Mermaid diagrams |
| 2. LLM interface refactor | Complete (`ff5d96d`) | tenacity retries + JSON helper + typed exceptions |
| 3. Config centralization | Complete (`1f21579`) | model/CORS/timeout via `config/settings.py` |
| 4. CLI consolidation + logging | Complete (`41ebb81`) | CLI cleanup + structured logging |
| 5. Backend test coverage | Complete (`3c853d7`) | 137 passing + 1 xfail, 77.2% backend coverage |
| 6. Frontend test scaffolding | Complete (`17891b9`) | vitest + RTL scaffolding, 17 frontend tests |
| 7. Frontend polish | Complete (`080f180`) | ReviewPage 604→260, ErrorBoundary, ErrorBanner |

## Revision Log

- 2026-05-09 — Initial roadmap created. Goal scope captured from user input including six explicit improvement areas (a–f). Milestones ordered documentation → core refactor → cleanup → tests → frontend polish per user direction.
