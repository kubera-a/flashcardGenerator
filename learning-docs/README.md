# Learning Docs

A self-contained tour of every concept and best practice the flashcardGenerator codebase touches.

These docs are derived from `ROADMAP.md`'s Knowledge Map (Foundation, Equip, Absorb, Elevate sections) plus a careful reading of the source. Each doc is ~1-3 pages, includes runnable code examples grounded in this codebase, and ends with "Putting it together" workflows and Common Mistakes.

## How to use

- **New to the codebase?** Start with `01-end-to-end-flow.md` and read 01-03 in order. After that you have the foundational mental model.
- **Starting a milestone?** Read the matching concept doc(s) before writing code:
  - M1 (docs) → `04-mermaid-diagrams.md` + best-practice 07 (ADRs)
  - M2 (LLM refactor) → `03-llm-interface-duplication-bug.md` + `05-tenacity-bounded-retry.md` + best-practices 02, 03
  - M3 (config) → best-practice 01
  - M4 (CLI + logging) → best-practice 04
  - M5 (backend tests) → `06-pytest-fixtures-sdk-mocking.md` + best-practice 05
  - M6 (frontend tests) → `07-vitest-react-testing-library.md`
  - M7 (frontend polish) → `08-fastapi-lifespan-sqlalchemy-di.md` (background context only)
- **Adding a new feature?** Skim best-practices 01-07 to make sure your change respects the patterns the codebase has chosen.

## Concept docs

| # | File | What it covers |
|---|------|----------------|
| 01 | [end-to-end-flow](./01-end-to-end-flow.md) | The complete call graph from "user uploads PDF" to "Anki CSV downloads" |
| 02 | [two-ingestion-paths](./02-two-ingestion-paths.md) | PDF native vs PDF text-extracted vs markdown-ZIP — three paths, when each runs |
| 03 | [llm-interface-duplication-bug](./03-llm-interface-duplication-bug.md) | Why the recursive retry + string-matched errors are a P1 bug, not a smell |
| 04 | [mermaid-diagrams](./04-mermaid-diagrams.md) | Sequence/flowchart/state diagrams for `ARCHITECTURE.md` and `FLOW.md` |
| 05 | [tenacity-bounded-retry](./05-tenacity-bounded-retry.md) | Replacement library for retry with backoff, jitter, observability |
| 06 | [pytest-fixtures-sdk-mocking](./06-pytest-fixtures-sdk-mocking.md) | Test fixtures, conftest.py, mocking the LLM SDK clients |
| 07 | [vitest-react-testing-library](./07-vitest-react-testing-library.md) | Frontend test runner setup and the three M6 smoke tests |
| 08 | [fastapi-lifespan-sqlalchemy-di](./08-fastapi-lifespan-sqlalchemy-di.md) | Lifespan, `SessionLocal`, `get_db`, `Depends`, `dependency_overrides` |
| 09 | [llm-provider-abstraction-prompt-evolution-anki-export](./09-llm-provider-abstraction-prompt-evolution-anki-export.md) | Strategy pattern, the prompt evolution loop, AnkiConnect vs CSV |

## Best practices

Lives in `best-practices/`. Each doc has the structure: anti-pattern → recommended pattern → worked example → common mistakes.

| # | File | What it covers |
|---|------|----------------|
| 01 | [configuration-centralization](./best-practices/01-configuration-centralization.md) | One source of truth in `config/settings.py`; no scattered defaults |
| 02 | [typed-exceptions-over-string-matching](./best-practices/02-typed-exceptions-over-string-matching.md) | Catch `RateLimitError`, not `"rate limit" in str(e)` |
| 03 | [bounded-retries](./best-practices/03-bounded-retries.md) | Bounded attempts, exponential backoff, jitter, observability |
| 04 | [structured-logging](./best-practices/04-structured-logging.md) | `logger.getLogger(__name__)`, no `print`, dictConfig at startup |
| 05 | [test-fixtures](./best-practices/05-test-fixtures.md) | conftest.py discipline, function-scope by default, named fixtures |
| 06 | [contract-first-api-design](./best-practices/06-contract-first-api-design.md) | Pydantic schemas first, response_model on every route, TS-types in sync |
| 07 | [adr-decision-log-discipline](./best-practices/07-adr-decision-log-discipline.md) | When and how to write ADRs in `docs/decisions/` |

## Cross-reference

Each milestone in `ROADMAP.md` aligns with one or more learning docs:

```
M1 docs       → 04 (mermaid), bp/07 (ADR)
M2 LLM        → 03 (bug analysis), 05 (tenacity), bp/02 (typed exceptions), bp/03 (retries)
M3 config     → bp/01 (config centralization)
M4 CLI/logs   → bp/04 (structured logging)
M5 BE tests   → 06 (fixtures), bp/05 (conftest discipline)
M6 FE tests   → 07 (vitest)
M7 FE polish  → 01 (flow recap)

Foundation:   01, 02, 03 — read all before any milestone
Cross-cutting: 08 (FastAPI/SQLAlchemy plumbing), 09 (provider/evolution/export)
                bp/06 (API contract — applies to every route change)
```

## Notes on currency

- These docs were written 2026-05-09 against repo state at commit `80a597e`.
- Library APIs (especially Anthropic SDK error types and Pydantic v2) move fast; verify against the SDK's `_exceptions.py` if behavior differs from what's documented here.
- The "Putting it together" worked examples reference real file paths; if a refactor moves code, update the referenced lines.
