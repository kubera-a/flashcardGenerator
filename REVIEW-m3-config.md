# Review: Milestone 3 — Centralize configuration through `config/settings.py`

## Status
**Phase:** in-progress (spec frozen)
**Started:** 2026-05-09T07:12:37Z at `ff5d96d` (merge-base of `main`)
**Completed:** —
**Run mode:** autonomous (`/phased-plan-auto`)
**Learning-milestone overlap:** Milestone 3 of `ROADMAP.md` (configuration centralization) — this skill invocation is the explicit opt-in.
**Remote:** `git@github.com:kubera-a/flashcardGenerator.git`

---

## 1. Motivation

Milestone 2 deduplicated the JSON-extraction logic and replaced unbounded recursive rate-limit retries with a `tenacity`-driven typed-exception backoff. With the LLM interface now structurally clean, the next layer of defects becomes legible: the codebase has **three different defaults for "the Anthropic model"** spread across `_call_anthropic` (`claude-3-opus-20240229`), `_call_anthropic_with_pdf` (`claude-sonnet-4-5-20250514`), and `_call_anthropic_with_images` (`claude-sonnet-4-5-20250514`); the canonical `config/settings.py` says `claude-sonnet-4-5`. A reader of `config/settings.py` thinks they know the model; they don't, because four `params.get("model", "<some-string>")` calls override the configured value if the caller drops `model` from kwargs. Per `learning-docs/best-practices/01-configuration-centralization.md`, this is a duplication-drift bug that costs money silently rather than crashing visibly.

The same anti-pattern repeats for CORS origins (hardcoded list of four URLs in `backend/main.py:54-59`) and HTTP timeouts (literal `httpx.Timeout(600.0, connect=5.0)` repeated three times in `modules/llm_interface.py`). A sysadmin who needs to add a staging origin or shorten a connect timeout has to ship code, not edit a config file or set an env var. That's a deployment-flexibility regression, not just a style issue.

M3's strategic framing in `ROADMAP.md`: "**No magic strings for models, CORS origins, or timeouts outside `config/settings.py`.**" One source of truth, env-overridable for values that vary between environments, schema documented in `.env.template`. The "Elevate" roadmap defers `pydantic_settings.BaseSettings` (which would add startup validation) — naive `os.getenv` is sufficient until config bugs become a recurring pain.

## 2. Goals & non-goals

**Goals:**
- Add `default_model` per provider in `LLM_CONFIG` so model names live in `config/settings.py` only.
- Strip every `params.get("model", "<literal>")` fallback from `modules/llm_interface.py`. Same for the duplicated `temperature`/`max_tokens` literals while we're at it (the same pattern, same fix).
- Add a `BACKEND_CONFIG` section to `config/settings.py` with three env-driven values: `CORS_ALLOWED_ORIGINS` (comma-separated list), `LLM_REQUEST_TIMEOUT_SECONDS` (default `600.0`), `LLM_CONNECT_TIMEOUT_SECONDS` (default `5.0`).
- Wire `backend/main.py` to read CORS origins from settings; wire `modules/llm_interface.py` to read timeouts from settings.
- Document each new env var in `.env.template` with one-line comments.
- Acceptance-criteria greps from ROADMAP M3 must pass: `gpt-4`, `claude-3-opus-20240229`, `claude-sonnet-4-5-20250514` matches outside `config/settings.py`/tests/docs are zero. `httpx.Timeout(...)` in `llm_interface.py` reads from settings. CORS in `backend/main.py` from settings. CLI smoke-test still loads (or fails cleanly with no-keys `ValueError`).

**Non-goals:**
- **No `pydantic_settings.BaseSettings`.** Listed as an Elevate item in ROADMAP; trigger condition (recurring config bugs) hasn't been hit. Plain `os.getenv` only.
- **No changes to `modules/anki_connect.py` `httpx.Timeout(30.0, connect=5.0)`.** That's the AnkiConnect call timeout, not an LLM timeout; out of scope per the task. Will flag for a future M3-style sweep but not touch.
- **No new test scaffolding for backend services or API routes.** That's M5.
- **No CLI entrypoint consolidation.** That's M4.
- **No frontend changes.** That's M6/M7.
- **`AnkiConnect URL` env handling unchanged.** Already env-driven in `config/settings.py`. Verify it doesn't regress; do not modify.

---

## 3. Pre-execution spec  [FROZEN at ff5d96d]

### Phase 1: Extend `config/settings.py` with model defaults and backend config

**Goal:** Add per-provider `default_model` to `LLM_CONFIG`; introduce `BACKEND_CONFIG` (or top-level constants) covering CORS origins, LLM request timeout, LLM connect timeout — all env-driven with the current hardcoded values as defaults.

**Files:**
- `config/settings.py` (modify)

**Verify:**
```bash
./.venv/bin/python -c "from config.settings import LLM_CONFIG, CORS_ALLOWED_ORIGINS, LLM_REQUEST_TIMEOUT_SECONDS, LLM_CONNECT_TIMEOUT_SECONDS; \
  assert LLM_CONFIG['openai']['model'] == 'gpt-4'; \
  assert LLM_CONFIG['anthropic']['model'] == 'claude-sonnet-4-5'; \
  assert isinstance(CORS_ALLOWED_ORIGINS, list) and len(CORS_ALLOWED_ORIGINS) == 4; \
  assert LLM_REQUEST_TIMEOUT_SECONDS == 600.0; \
  assert LLM_CONNECT_TIMEOUT_SECONDS == 5.0; \
  print('phase1 OK')"
```

**Acceptance:**
- [ ] `LLM_CONFIG[<provider>]["model"]` is the single source of truth for the default model per provider.
- [ ] `CORS_ALLOWED_ORIGINS` reads from `os.getenv("CORS_ALLOWED_ORIGINS", <default>)`, comma-split, whitespace-stripped, empties skipped.
- [ ] `LLM_REQUEST_TIMEOUT_SECONDS` reads from `os.getenv("LLM_REQUEST_TIMEOUT_SECONDS", "600.0")` and casts to `float`.
- [ ] `LLM_CONNECT_TIMEOUT_SECONDS` reads from `os.getenv("LLM_CONNECT_TIMEOUT_SECONDS", "5.0")` and casts to `float`.
- [ ] `ANKI_CONNECT_URL` env behavior is preserved (no regression).

### Phase 2: Strip magic strings from `modules/llm_interface.py`; read timeouts from settings

**Goal:** Remove every `params.get("model", "<literal>")` fallback in `modules/llm_interface.py` (4 sites), replace `httpx.Timeout(600.0, connect=5.0)` (3 sites) with reads from `config/settings.py`. Also remove the per-method literal fallbacks for `temperature` (`0.3`) and `max_tokens` (`1000` / `4096`) so the only defaults live in `LLM_CONFIG`.

**Files:**
- `modules/llm_interface.py` (modify)

**Verify:**
```bash
# 1. Magic strings gone outside settings/tests/docs.
grep -rn -E '"gpt-4"|claude-3-opus-20240229|claude-sonnet-4-5-20250514' \
  /Users/benjamin/Desktop/flashcardGenerator/modules \
  /Users/benjamin/Desktop/flashcardGenerator/backend \
  /Users/benjamin/Desktop/flashcardGenerator/utils \
  /Users/benjamin/Desktop/flashcardGenerator/scripts 2>/dev/null

# 2. httpx.Timeout in llm_interface.py reads from settings (no literals).
grep -nE 'httpx\.Timeout\(' /Users/benjamin/Desktop/flashcardGenerator/modules/llm_interface.py

# 3. M2 unit tests still pass.
./.venv/bin/pytest tests/test_llm_interface.py -q
```

**Acceptance:**
- [ ] Grep #1 returns zero matches.
- [ ] Grep #2 shows `httpx.Timeout(LLM_REQUEST_TIMEOUT_SECONDS, connect=LLM_CONNECT_TIMEOUT_SECONDS)` (or equivalent) at all three call sites.
- [ ] All 9 tests in `tests/test_llm_interface.py` pass with no regressions.
- [ ] No fallback literals in `params.get("model", ...)`, `params.get("temperature", ...)`, `params.get("max_tokens", ...)`.

### Phase 3: Wire `backend/main.py` to settings-driven CORS

**Goal:** `backend/main.py`'s `CORSMiddleware` reads `allow_origins=CORS_ALLOWED_ORIGINS` from `config.settings`; the four hardcoded URLs are gone from this file.

**Files:**
- `backend/main.py` (modify)

**Verify:**
```bash
# 1. allow_origins references settings, not a literal list.
grep -nE 'allow_origins\s*=' /Users/benjamin/Desktop/flashcardGenerator/backend/main.py

# 2. App still imports cleanly.
./.venv/bin/python -c "import backend.main; print('main OK')"
```

**Acceptance:**
- [ ] `grep` shows `allow_origins=CORS_ALLOWED_ORIGINS` (no literal `localhost:5173` etc.).
- [ ] `backend.main` imports without error.

### Phase 4: Document new env vars in `.env.template`

**Goal:** Update `.env.template` to document `CORS_ALLOWED_ORIGINS`, `LLM_REQUEST_TIMEOUT_SECONDS`, `LLM_CONNECT_TIMEOUT_SECONDS`, plus optional `OPENAI_MODEL` / `ANTHROPIC_MODEL` overrides if Phase 1 made them env-overridable. Each var: one short comment explaining what it does and what the default is.

**Files:**
- `.env.template` (modify)

**Verify:**
```bash
grep -E 'CORS_ALLOWED_ORIGINS|LLM_REQUEST_TIMEOUT_SECONDS|LLM_CONNECT_TIMEOUT_SECONDS' \
  /Users/benjamin/Desktop/flashcardGenerator/.env.template
```

**Acceptance:**
- [ ] All three env vars are mentioned with a one-line comment each.
- [ ] No secrets are added to the template (it's checked into git).

### Phase 5: Smoke-test + lint

**Goal:** Confirm the CLI loads end-to-end, all M2 tests pass, ruff is clean on touched files.

**Files:** none (verification only).

**Verify:**
```bash
# CLI loads (will exit 1 with a clean ValueError if API keys absent — that's pass)
./.venv/bin/python cli.py check-api --llm openai 2>&1; echo "exit: $?"

# M2 tests
./.venv/bin/pytest tests/test_llm_interface.py -q

# Lint touched files only
~/.local/bin/ruff check config/settings.py modules/llm_interface.py backend/main.py
~/.local/bin/ruff format --check config/settings.py modules/llm_interface.py backend/main.py
```

**Acceptance:**
- [ ] CLI either succeeds (if real keys in env) or fails cleanly with the no-keys `ValueError`. No `ImportError` / `AttributeError` / `KeyError` from the config refactor.
- [ ] `tests/test_llm_interface.py` — 9 pass, 0 regressions.
- [ ] `ruff check` clean on touched files.
- [ ] `ruff format --check` clean on touched files.

---

## 4. Approach & design patterns

| Pattern | Rationale (one line) | Where it lives |
|---|---|---|
| Single source of truth (canonical config) | Eliminate drift between three Anthropic-model defaults that disagreed at runtime. | `config/settings.py` `LLM_CONFIG`, `CORS_ALLOWED_ORIGINS`, `LLM_*_TIMEOUT_SECONDS` (filled at execution time) |
| Env-driven config with sensible defaults | A sysadmin can flip a staging URL or timeout without a code ship. | `os.getenv("CORS_ALLOWED_ORIGINS", _DEFAULT_CORS)` and similar (filled at execution time) |
| Schema documentation via `.env.template` | One file lists every configurable env var, so a new contributor can self-onboard. | `.env.template` (filled at execution time) |
| Naive-first config (no pydantic-settings) | Validation-at-startup not yet justified; trigger is "config bugs become recurring pain", not yet observed. | Plain `os.getenv` reads, type-coerced inline. (filled at execution time) |
| Read settings as module-level constants, not function-local | Re-reading env every call obscures where defaults come from and slows hot paths; constants are imported once at startup. | `from config.settings import LLM_REQUEST_TIMEOUT_SECONDS, ...` (filled at execution time) |

#### Pattern code

*To be filled in during execution.*

## 5. Alternatives considered

#### Fork A — Where to put backend-level config (CORS, timeouts)

```python
# Rejected — separate `backend/config.py` for backend-only values
# config/settings.py            (model names, paths)
# backend/config.py             (CORS, timeouts)
# backend/services/config.py    (service-level knobs)

# Chosen — single `config/settings.py` for everything
# config/settings.py — model names, paths, CORS, timeouts, AnkiConnect URL.
```

The "Common Mistakes" callout in `learning-docs/best-practices/01-configuration-centralization.md` warns specifically against splitting config across modules: "There's a `config.py` AND an `env.py` AND constants in `app.py` is the start of the same drift problem you were trying to solve." One file means one place to look, one place to grep, one place to update `.env.template` against. The minor downside (some "backend-y" knobs in a "config" file) is far outweighed by the discoverability win.

#### Fork B — `pydantic_settings.BaseSettings` vs plain `os.getenv`

```python
# Rejected — pydantic-settings (validation at startup)
from pydantic_settings import BaseSettings, SettingsConfigDict
class BackendSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env")
    cors_allowed_origins: list[str] = ["http://localhost:5173", ...]
    llm_request_timeout_seconds: float = 600.0
    llm_connect_timeout_seconds: float = 5.0
backend_settings = BackendSettings()

# Chosen — naive os.getenv with inline type coercion
_DEFAULT_CORS = "http://localhost:5173,http://127.0.0.1:5173,..."
CORS_ALLOWED_ORIGINS = [
    o.strip() for o in os.getenv("CORS_ALLOWED_ORIGINS", _DEFAULT_CORS).split(",") if o.strip()
]
LLM_REQUEST_TIMEOUT_SECONDS = float(os.getenv("LLM_REQUEST_TIMEOUT_SECONDS", "600.0"))
LLM_CONNECT_TIMEOUT_SECONDS = float(os.getenv("LLM_CONNECT_TIMEOUT_SECONDS", "5.0"))
```

ROADMAP M3 explicitly defers `pydantic_settings` as an "Elevate" item with default `naive-first`. Trigger to upgrade: when config bugs become a recurring pain point (e.g. `MAX_TOKENS=abc` errors only at first API call instead of at startup; or settings spread across enough fields that "what env vars affect the app?" stops being answerable by reading one file). Not yet hit. The chosen form is ~6 lines, has zero new dependencies, and matches the existing style in `config/settings.py`.

#### Fork C — Comma-split parsing for `CORS_ALLOWED_ORIGINS`

```python
# Rejected — JSON-list env var
# CORS_ALLOWED_ORIGINS=["http://localhost:5173","http://localhost:3000"]
import json
CORS_ALLOWED_ORIGINS = json.loads(os.getenv("CORS_ALLOWED_ORIGINS", '[...]'))

# Chosen — comma-separated string, split + strip
# CORS_ALLOWED_ORIGINS=http://localhost:5173,http://localhost:3000
_DEFAULT_CORS = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000,http://127.0.0.1:3000"
CORS_ALLOWED_ORIGINS = [
    o.strip() for o in os.getenv("CORS_ALLOWED_ORIGINS", _DEFAULT_CORS).split(",") if o.strip()
]
```

Comma-separated is the conventional shape (e.g. `PATH`, `PYTHONPATH`); JSON-in-env-var is awkward to write in a `docker-compose.yml` or `.env` file (escaping). Splitting also tolerates trailing commas, leading whitespace, and accidental empty segments — `if o.strip()` filters them.

#### Fork D — Where to put the per-provider model default

```python
# Rejected — new top-level OPENAI_DEFAULT_MODEL / ANTHROPIC_DEFAULT_MODEL constants
OPENAI_DEFAULT_MODEL = os.getenv("OPENAI_MODEL", "gpt-4")
ANTHROPIC_DEFAULT_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5")
LLM_CONFIG = {
    "openai": {"model": OPENAI_DEFAULT_MODEL, ...},
    ...
}

# Chosen — keep it inside LLM_CONFIG only (already exists)
LLM_CONFIG = {
    "openai": {
        "model": os.getenv("OPENAI_MODEL", "gpt-4"),
        ...
    },
    "anthropic": {
        "model": os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5"),
        ...
    },
}
```

`LLM_CONFIG` already exists and `LLMInterface.__init__` already does `self.config = LLM_CONFIG.get(self.provider, {})`. Adding parallel top-level constants would be redundant — every consumer either reads through `self.config` or could be wired to. The chosen form requires zero new lookups in calling code: just remove the `params.get("model", "<literal>")` fallback because `LLM_CONFIG[provider]["model"]` is already in `params` via the `{**self.config, **kwargs}` spread.

---

## 6. Change manifest  [delta against spec]

*To be filled in during execution.*

## 7. Per-change breakdown

*To be filled in during execution.*

## 8. Simplification pass

*To be filled in after Step 3.5.*

## 9. Verification log

*To be filled in during execution.*

## 10. Best-practice notes & external docs

*To be filled in during execution.*

## 11. Reviewer findings  [from independent reviewer subagent]

*To be filled in by the end-of-run reviewer.*

## 12. Production deltas & future plans

*To be filled in by the end-of-run reviewer.*

## 13. Consequences & known follow-ups

*To be filled in at end-of-run.*

## 14. Appendix

*To be filled in at end-of-run.*

---

### How to read this document
Section 3 is what we promised. Section 6 is what we delivered. Section 8 is what `/simplify` cleaned up afterwards. Section 11 is what an independent reviewer thinks. Section 12 is the road ahead. Section 13 is what's still outstanding.
