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
| Single source of truth (canonical config) | Eliminate drift between three Anthropic-model defaults that disagreed at runtime. | `config/settings.py:70-81` (`LLM_CONFIG`), `:97-101` (`CORS_ALLOWED_ORIGINS`), `:109-114` (timeouts) |
| Env-driven config with sensible defaults | A sysadmin can flip a staging URL or timeout without a code ship. | `config/settings.py:72,77,99,109,112` (`os.getenv` reads with literal defaults) |
| Schema documentation via `.env.template` | One file lists every configurable env var, so a new contributor can self-onboard. | `.env.template:8-26` |
| Naive-first config (no pydantic-settings) | Validation-at-startup not yet justified; trigger is "config bugs become recurring pain", not yet observed. | All `os.getenv` reads in `config/settings.py` (no `BaseSettings` introduced) |
| Read settings as module-level constants, not function-local | Re-reading env every call obscures where defaults come from and slows hot paths; constants are imported once at startup. | `modules/llm_interface.py:25-32` (imports), `:79-81` (`_LLM_TIMEOUT`) |

#### Pattern code

**Single source of truth** — `LLM_CONFIG` in `config/settings.py` is the only place a default model name appears as a literal:

```python
# config/settings.py
LLM_CONFIG = {
    "openai": {
        "model": os.getenv("OPENAI_MODEL", "gpt-4"),
        "temperature": 0,
        "max_tokens": 1000,
    },
    "anthropic": {
        "model": os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5"),
        "temperature": 0,
        "max_tokens": 32768,
    },
}
```

Call sites read through `params["model"]` (no fallback) — the `LLMInterface.__init__` spread `{**self.config, **kwargs}` guarantees the key is always present, so a missing key would fail loud at import-time with a meaningful `KeyError` rather than silently using a stale literal:

```python
# modules/llm_interface.py
params = {**self.config, **kwargs}
response = self.client.chat.completions.create(
    model=params["model"],          # was: params.get("model", "gpt-4")
    temperature=params["temperature"],
    max_tokens=params["max_tokens"],
    ...
)
```

**Env-driven config with sensible defaults** — `CORS_ALLOWED_ORIGINS` reads from `os.getenv` with a comma-separated default; the parsing is forgiving (whitespace stripped, empty segments skipped):

```python
# config/settings.py
_DEFAULT_CORS_ORIGINS = (
    "http://localhost:5173,"
    "http://127.0.0.1:5173,"
    "http://localhost:3000,"
    "http://127.0.0.1:3000"
)
CORS_ALLOWED_ORIGINS: list[str] = [
    origin.strip()
    for origin in os.getenv("CORS_ALLOWED_ORIGINS", _DEFAULT_CORS_ORIGINS).split(",")
    if origin.strip()
]
```

**Schema documentation via `.env.template`** — every new env var documented with one comment block + a commented-out example showing the default value. The reader of the template knows what's tunable and what the defaults are without opening the source:

```bash
# Comma-separated list of allowed CORS origins for the FastAPI backend.
# Default covers local Vite (:5173) and Docker frontend (:3000) on both
# `localhost` and `127.0.0.1`. Override in staging/production.
# CORS_ALLOWED_ORIGINS=https://staging.example.com,https://app.example.com
```

**Read settings as module-level constants** — both timeouts hoisted into a single `_LLM_TIMEOUT = httpx.Timeout(...)` constant, used by all three Anthropic call sites. The setting is read once at module import, not per-call:

```python
# modules/llm_interface.py
_LLM_TIMEOUT = httpx.Timeout(
    LLM_REQUEST_TIMEOUT_SECONDS, connect=LLM_CONNECT_TIMEOUT_SECONDS
)

# ...later, in three different call sites:
response = self.client.messages.create(
    ...,
    timeout=_LLM_TIMEOUT,
)
```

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

| File | Change | Why | Lines | Permalink | IDE |
|---|---|---|---|---|---|
| `config/settings.py` | modified | Add per-provider env-overridable model defaults; introduce `CORS_ALLOWED_ORIGINS`, `LLM_REQUEST_TIMEOUT_SECONDS`, `LLM_CONNECT_TIMEOUT_SECONDS`. | +51 -7 | [GitHub @9cbab6b](https://github.com/kubera-a/flashcardGenerator/blob/9cbab6b/config/settings.py) | [open](vscode://file/Users/benjamin/Desktop/flashcardGenerator/config/settings.py) |
| `modules/llm_interface.py` | modified | Strip 4 `params.get("model", "<literal>")` fallbacks + 4 temperature/max_tokens fallbacks; replace 3 `httpx.Timeout(600.0, connect=5.0)` with reads from settings; (simplify) hoist to module-level `_LLM_TIMEOUT`. | +25 -19 | [GitHub @29a959c](https://github.com/kubera-a/flashcardGenerator/blob/29a959c/modules/llm_interface.py) | [open](vscode://file/Users/benjamin/Desktop/flashcardGenerator/modules/llm_interface.py) |
| `backend/main.py` | modified | `allow_origins=CORS_ALLOWED_ORIGINS` (was a literal 4-URL list); ruff-format incidentally rewrapped `recover_stuck_sessions` query call. | +13 -12 | [GitHub @26e1bc1](https://github.com/kubera-a/flashcardGenerator/blob/26e1bc1/backend/main.py) | [open](vscode://file/Users/benjamin/Desktop/flashcardGenerator/backend/main.py) |
| `.env.template` | modified | Document `OPENAI_MODEL`, `ANTHROPIC_MODEL`, `CORS_ALLOWED_ORIGINS`, `LLM_REQUEST_TIMEOUT_SECONDS`, `LLM_CONNECT_TIMEOUT_SECONDS`, `ANKI_CONNECT_URL` with one-line comments + commented example for each. | +25 -1 | [GitHub @414e67d](https://github.com/kubera-a/flashcardGenerator/blob/414e67d/.env.template) | [open](vscode://file/Users/benjamin/Desktop/flashcardGenerator/.env.template) |
| `REVIEW-m3-config.md` | new | This document. | +file | [GitHub @HEAD](https://github.com/kubera-a/flashcardGenerator/blob/HEAD/REVIEW-m3-config.md) | [open](vscode://file/Users/benjamin/Desktop/flashcardGenerator/REVIEW-m3-config.md) |

## 7. Per-change breakdown

### `config/settings.py` (modified)
**Why:** Become the single canonical home for every model default, CORS origin, and LLM timeout. ROADMAP M3 acceptance criterion is "the literal strings `gpt-4`, `claude-3-opus-20240229`, `claude-sonnet-4-5-20250514` return matches only in `config/settings.py`, tests, and docs" — this file is now the only `.py` outside tests/docs that contains those literals.

**Key constructs:** `LLM_CONFIG` (extended); `CORS_ALLOWED_ORIGINS` (new); `LLM_REQUEST_TIMEOUT_SECONDS`, `LLM_CONNECT_TIMEOUT_SECONDS` (new).

**Code anchor:** [GitHub @9cbab6b#L70-L114](https://github.com/kubera-a/flashcardGenerator/blob/9cbab6b/config/settings.py#L70-L114) · [open file](vscode://file/Users/benjamin/Desktop/flashcardGenerator/config/settings.py:70:1) · `config/settings.py:70`

```python
LLM_CONFIG = {
    "openai": {
        "model": os.getenv("OPENAI_MODEL", "gpt-4"),
        "temperature": 0,
        "max_tokens": 1000,
    },
    "anthropic": {
        "model": os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5"),
        "temperature": 0,
        "max_tokens": 32768,
    },
}

_DEFAULT_CORS_ORIGINS = (
    "http://localhost:5173,"
    "http://127.0.0.1:5173,"
    "http://localhost:3000,"
    "http://127.0.0.1:3000"
)
CORS_ALLOWED_ORIGINS: list[str] = [
    origin.strip()
    for origin in os.getenv("CORS_ALLOWED_ORIGINS", _DEFAULT_CORS_ORIGINS).split(",")
    if origin.strip()
]

LLM_REQUEST_TIMEOUT_SECONDS: float = float(
    os.getenv("LLM_REQUEST_TIMEOUT_SECONDS", "600.0")
)
LLM_CONNECT_TIMEOUT_SECONDS: float = float(
    os.getenv("LLM_CONNECT_TIMEOUT_SECONDS", "5.0")
)
```

**Walkthrough:**

`LLM_CONFIG` was extended in two places: the `openai.model` literal `"gpt-4"` is now `os.getenv("OPENAI_MODEL", "gpt-4")`, and the `anthropic.model` literal `"claude-sonnet-4-5"` is now `os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5")`. The defaults preserve M2's runtime behavior. The env-overrides are purely additive — a deployment can pin a specific model version without code changes, but no existing behavior depends on the env vars being set.

`CORS_ALLOWED_ORIGINS` is parsed from a comma-separated env string. The two layers of `.strip()` plus the `if origin.strip()` filter make the parser tolerant of trailing commas, internal whitespace, and accidental empty segments — common shapes for env vars edited by humans. Format chosen over JSON-in-env (Fork C in Section 5) because comma-separated is the conventional shape for list-typed env vars.

The two timeouts are explicitly cast to `float` so a typo like `LLM_REQUEST_TIMEOUT_SECONDS=abc` fails at startup with a clear `ValueError`, not at the first LLM call with an opaque httpx error. This is the only validation we get from the naive-first approach; it's enough for now (Fork B). Both are typed `: float` so static analyzers can sanity-check downstream uses.

`ANKI_CONNECT_URL` (already env-driven before M3) is unchanged in semantics. `ruff format` incidentally rewrapped its `os.getenv(...)` call onto one line — pure formatting, no behavior change.

### `modules/llm_interface.py` (modified)
**Why:** Strip every magic string and timeout literal. Read everything from `config/settings.py`. Hoist the shared `httpx.Timeout` to a module constant so the call sites stay scannable.

**Key constructs:** `_LLM_TIMEOUT` (new module constant, post-simplify); 4× call-site updates (`_call_openai`, `_call_anthropic`, `_call_anthropic_with_pdf`, `_call_anthropic_with_images`).

**Code anchor:** [GitHub @29a959c#L79-L81](https://github.com/kubera-a/flashcardGenerator/blob/29a959c/modules/llm_interface.py#L79-L81) · [open file](vscode://file/Users/benjamin/Desktop/flashcardGenerator/modules/llm_interface.py:79:1) · `modules/llm_interface.py:79`

```python
# Module-level (post-simplify)
_LLM_TIMEOUT = httpx.Timeout(
    LLM_REQUEST_TIMEOUT_SECONDS, connect=LLM_CONNECT_TIMEOUT_SECONDS
)

# Three call sites use it:
response = self.client.messages.create(
    model=params["model"],
    system=system_prompt,
    messages=[{"role": "user", "content": ...}],
    temperature=params["temperature"],
    max_tokens=params["max_tokens"],
    timeout=_LLM_TIMEOUT,
)
```

**Walkthrough:**

The 4 model-literal call sites all followed `params.get("model", "<some-string>")`. The `params` dict is built once per call as `{**self.config, **kwargs}`, where `self.config = LLM_CONFIG.get(self.provider, {})`. So `params["model"]` is *always* present as long as `self.config` is — which is guaranteed by `LLM_CONFIG` having `openai` and `anthropic` keys. The fallback was therefore dead code: it could never trigger via the public API (which forces provider to one of the two known values in `__init__`). The only way to hit it would be to manually mutate `LLM_CONFIG` to drop the `model` key — at which point a `KeyError` is more diagnostic than a stale string default. Same logic applied to `temperature` and `max_tokens`.

The temperature situation deserves a note: the **previous code's** in-call fallback was `0.3`, but `LLM_CONFIG` says `temperature: 0` for both providers. So in M2's state, no provider ever actually used `0.3` — `params["temperature"]` was always `0` from the config. The fallback literal was misleading: a reader thought "Anthropic defaults to 0.3" when it didn't. Removing the fallback removes the lie.

Similarly, `max_tokens` had per-method fallbacks of `1000`, `1000`, `4096`, `4096`. The `LLM_CONFIG` says `1000` for openai and `32768` for anthropic. The 4096 was unreachable for the same reason. Removing it tightens the contract: `LLM_CONFIG[provider]["max_tokens"]` is the answer.

The `httpx.Timeout(600.0, connect=5.0)` literals were hoisted in two stages: phase 2 inlined `httpx.Timeout(LLM_REQUEST_TIMEOUT_SECONDS, connect=LLM_CONNECT_TIMEOUT_SECONDS)` at all three sites; the simplify pass extracted the duplication into `_LLM_TIMEOUT`. Both stages preserve runtime behavior identically; the simplify is purely a readability win, made coherent by the fact that the constant is computed at module import (not per call) since the two settings constants are themselves frozen at module import.

### `backend/main.py` (modified)
**Why:** CORS configuration is now imported from `config.settings` instead of hardcoded inline.

**Key construct:** `app.add_middleware(CORSMiddleware, allow_origins=CORS_ALLOWED_ORIGINS, ...)`

**Code anchor:** [GitHub @26e1bc1#L52-L60](https://github.com/kubera-a/flashcardGenerator/blob/26e1bc1/backend/main.py#L52-L60) · [open file](vscode://file/Users/benjamin/Desktop/flashcardGenerator/backend/main.py:52:1) · `backend/main.py:52`

```python
from config.settings import CORS_ALLOWED_ORIGINS, EXPORTS_DIR

# Configure CORS — allowed origins are sourced from `config.settings`
# (env-driven via `CORS_ALLOWED_ORIGINS`, with sensible local-dev defaults
# for Vite on :5173 and Docker frontend on :3000). See `.env.template`.
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
```

**Walkthrough:**

The previous file had four URL literals inline. Adding a staging origin previously required editing this file (+ a commit + a deploy). Now it's a one-line `.env` edit. The inline comment points future readers to `.env.template` for the schema.

`ruff format` rewrapped the unrelated `db.query(DBSession).filter(...).all()` chain in `recover_stuck_sessions` from a one-liner to a multi-line form during phase 3. That's a no-op formatting nit shipped in the same commit because it kept the touched-files surface minimal.

### `.env.template` (modified)
**Why:** The template is the env-var schema. M3 added 5 new env-tunable knobs; each gets one comment block + a commented example showing the default value.

**Code anchor:** [GitHub @414e67d](https://github.com/kubera-a/flashcardGenerator/blob/414e67d/.env.template) · [open file](vscode://file/Users/benjamin/Desktop/flashcardGenerator/.env.template:1:1) · `.env.template:1`

```bash
# Override the default model per provider. Defaults live in
# `config/settings.py::LLM_CONFIG`. ...
# OPENAI_MODEL=gpt-4
# ANTHROPIC_MODEL=claude-sonnet-4-5

# Comma-separated list of allowed CORS origins for the FastAPI backend.
# Default covers local Vite (:5173) and Docker frontend (:3000) ...
# CORS_ALLOWED_ORIGINS=https://staging.example.com,https://app.example.com

# LLM HTTP timeouts in seconds, ...
# LLM_REQUEST_TIMEOUT_SECONDS=600.0
# LLM_CONNECT_TIMEOUT_SECONDS=5.0

# AnkiConnect URL ...
# ANKI_CONNECT_URL=http://host.docker.internal:8765
```

**Walkthrough:**

Each block follows the same pattern: prose comment (what it does, what the default covers), then a commented-out assignment showing the default value (so a user can uncomment, edit, and have a working override in seconds). `ANKI_CONNECT_URL` was already env-driven in code but undocumented in the template — added it here for completeness, since the M3 sweep is the natural place to close that gap.

## 8. Simplification pass

### Simplification 1 — `modules/llm_interface.py:227-243` Hoist `httpx.Timeout(...)` to module-level `_LLM_TIMEOUT` constant

**Commit:** [`29a959c`](https://github.com/kubera-a/flashcardGenerator/commit/29a959c) · [open file](vscode://file/Users/benjamin/Desktop/flashcardGenerator/modules/llm_interface.py:79:1) · `modules/llm_interface.py:79`
**Reasoning:** Phase 2 introduced three identical 3-line `httpx.Timeout(LLM_REQUEST_TIMEOUT_SECONDS, connect=LLM_CONNECT_TIMEOUT_SECONDS)` calls inside the three Anthropic `messages.create(...)` blocks. Same arguments, same call, three places — DRY violation. Cluttered the surrounding `model=`/`temperature=`/`max_tokens=` block visually.
**Justification:** The two source values (`LLM_REQUEST_TIMEOUT_SECONDS`, `LLM_CONNECT_TIMEOUT_SECONDS`) are module-level constants frozen at import. So is `httpx.Timeout(...)`. Hoisting to a module-level `_LLM_TIMEOUT` constant is functionally equivalent and reduces three 3-line blocks to one line each — `timeout=_LLM_TIMEOUT,`. Principle: DRY, "compute once at the right scope, not many times at the wrong scope."

```diff
+# Shared httpx timeout configuration for all Anthropic SDK calls.
+#
+# Both timeouts come from `config/settings.py`. The request timeout
+# bounds the full LLM round-trip; the connect timeout bounds only the
+# TCP handshake so a dead network surfaces fast. Defining this once at
+# module scope avoids three near-identical `httpx.Timeout(...)`
+# constructions per call site and keeps the call-site `messages.create`
+# blocks visually scannable.
+_LLM_TIMEOUT = httpx.Timeout(
+    LLM_REQUEST_TIMEOUT_SECONDS, connect=LLM_CONNECT_TIMEOUT_SECONDS
+)
+
+
 # Matches a fenced JSON code block: ```json ... ```

@@ -226,9 +239,7 @@ class LLMInterface:
             messages=[{"role": "user", "content": prompt}],
             temperature=params["temperature"],
             max_tokens=params["max_tokens"],
-            timeout=httpx.Timeout(
-                LLM_REQUEST_TIMEOUT_SECONDS, connect=LLM_CONNECT_TIMEOUT_SECONDS
-            ),
+            timeout=_LLM_TIMEOUT,
         )
         return response.content[0].text
```
(repeated identically at the two other call sites — `_call_anthropic_with_pdf` and `_call_anthropic_with_images`)

## 9. Verification log

| Phase | Test command | Result | Output snippet |
|---|---|---|---|
| 1 | `./.venv/bin/python -c "from config.settings import LLM_CONFIG, CORS_ALLOWED_ORIGINS, LLM_REQUEST_TIMEOUT_SECONDS, LLM_CONNECT_TIMEOUT_SECONDS, ANKI_CONNECT_URL; ..."` | pass | `phase1 OK` |
| 2 (grep #1) | `grep -rn -E '"gpt-4"\|claude-3-opus-20240229\|claude-sonnet-4-5-20250514' modules backend utils scripts` | pass | (no matches) |
| 2 (grep #2) | `grep -nE 'httpx\.Timeout\(' modules/llm_interface.py` | pass | 3 sites at lines 229, 399, 602 (post-phase2; later replaced by `_LLM_TIMEOUT`) |
| 2 (tests) | `./.venv/bin/pytest tests/test_llm_interface.py -q` | pass | `9 passed in 0.20s` |
| 3 (grep) | `grep -nE 'allow_origins\s*=' backend/main.py` | pass | `56:    allow_origins=CORS_ALLOWED_ORIGINS,` |
| 3 (import) | `./.venv/bin/python -c "import backend.main; print('main OK')"` | pass | `main OK` + `CORS: [Middleware(... allow_origins=['http://localhost:5173', ...])]` |
| 4 (grep) | `grep -E 'CORS_ALLOWED_ORIGINS\|LLM_REQUEST_TIMEOUT_SECONDS\|LLM_CONNECT_TIMEOUT_SECONDS\|OPENAI_MODEL\|ANTHROPIC_MODEL' .env.template` | pass | 5 matches |
| 5 (CLI smoke) | `./.venv/bin/python cli.py check-api --llm openai` | pass (clean failure) | `OpenAI API test failed: OpenAI API key is required but not provided` — the no-keys ValueError, swallowed by Click's `try/except` (acceptable per spec) |
| simplify | `./.venv/bin/pytest tests/test_llm_interface.py -q` | pass | `9 passed in 0.20s` |

**Lint:** `~/.local/bin/ruff check config/settings.py modules/llm_interface.py backend/main.py` — `All checks passed!`
**Format:** `~/.local/bin/ruff format --check config/settings.py modules/llm_interface.py backend/main.py` — `3 files already formatted`
**Full suite (final, post-simplify):** `./.venv/bin/pytest tests/ -q` — `1 failed, 14 passed, 1 warning in 0.22s`. The one failure is `tests/test_modules.py::TestPDFProcessor::test_clean_text` — pre-existing, **identical to baseline at `ff5d96d`**, unrelated to M3 (PDF text-cleaning regex assertion mismatch). M3 introduced zero regressions.

**Tooling note:** the project's nominal toolchain uses `uv` and the user's M3 task says `uv run python cli.py check-api`. `uv` was not available on the run host; `./.venv/bin/python` and `./.venv/bin/pytest` were used directly with the project's existing virtualenv. Functionally equivalent — same Python 3.12, same installed deps.

## 10. Best-practice notes & external docs

- **`os.getenv` standard idiom**: [Python docs — os.environ.get](https://docs.python.org/3/library/os.html#os.environ) — `os.getenv(key, default)` is sugar for `os.environ.get(key, default)`. Always returns a string when the key is set; default can be any type. We cast to `float` explicitly for timeouts because env vars are strings.

```python
LLM_REQUEST_TIMEOUT_SECONDS: float = float(
    os.getenv("LLM_REQUEST_TIMEOUT_SECONDS", "600.0")
)
```

- **Comma-split list-from-env idiom**: [12-Factor App — Config](https://12factor.net/config) — env vars are flat strings; lists are conventionally comma-separated (cf. `PATH`, `PYTHONPATH`). Robust parser strips whitespace and skips empties:

```python
CORS_ALLOWED_ORIGINS = [
    o.strip() for o in os.getenv("CORS_ALLOWED_ORIGINS", _DEFAULT).split(",") if o.strip()
]
```

- **`httpx.Timeout`**: [HTTPX docs — Timeout](https://www.python-httpx.org/advanced/timeouts/) — positional first argument is the *default* (used by read/write/pool); `connect=` overrides only the TCP-handshake budget. `httpx.Timeout(600.0, connect=5.0)` means "10 min for everything except connect; 5s connect budget".

```python
_LLM_TIMEOUT = httpx.Timeout(
    LLM_REQUEST_TIMEOUT_SECONDS,        # default for read/write/pool
    connect=LLM_CONNECT_TIMEOUT_SECONDS, # override connect only
)
```

- **FastAPI CORS middleware** (from Context7-style ref): [FastAPI docs — CORSMiddleware](https://fastapi.tiangolo.com/tutorial/cors/) — `allow_origins` accepts a list of strings; FastAPI does **not** auto-split CSV, so the comma-split must happen in our config layer:

```python
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ALLOWED_ORIGINS,  # already a list[str] from settings
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
```

- **Naive-first vs. pydantic-settings**: [pydantic-settings docs](https://docs.pydantic.dev/latest/concepts/pydantic_settings/) — would give us startup validation (typo in `LLM_REQUEST_TIMEOUT_SECONDS=abc` fails at import) and `.env` auto-load. Deferred per ROADMAP M3 "Elevate" — trigger to revisit is "config bugs become recurring pain point." Not yet hit; the inline `float(...)` casts give us minimal startup validation for free.

```python
# Naive-first (what we did):
LLM_REQUEST_TIMEOUT_SECONDS: float = float(os.getenv("LLM_REQUEST_TIMEOUT_SECONDS", "600.0"))

# pydantic-settings (Elevate target — not introduced in M3):
class BackendSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env")
    llm_request_timeout_seconds: float = Field(default=600.0, gt=0)
```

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
