# Best Practice 01 — Configuration Centralization

**One source of truth for every magic string, model name, timeout, and env-driven setting.** No `os.getenv("FOO", "default")` scattered across modules; no hardcoded `"gpt-4"` in 8 places.

---

## Why this matters in flashcardGenerator

Today, `modules/llm_interface.py` has these defaults sprinkled across four methods:

```python
# line 70:    model=params.get("model", "gpt-4"),
# line 103:   model=params.get("model", "claude-3-opus-20240229"),
# line 285:   model=params.get("model", "claude-sonnet-4-5-20250514"),
# line 504:   model=params.get("model", "claude-sonnet-4-5-20250514"),
```

Three of these strings disagree with the canonical config:

```python
# config/settings.py:57-68
LLM_CONFIG = {
    "openai": {"model": "gpt-4", ...},
    "anthropic": {"model": "claude-sonnet-4-5", ...},  # !!
}
```

So the runtime answer to "what Anthropic model do we use?" depends on which code path you hit. `_call_anthropic` (text-only) defaults to `claude-3-opus-20240229` — a deprecated legacy model. `_call_anthropic_with_pdf` defaults to `claude-sonnet-4-5-20250514`. The settings file says `claude-sonnet-4-5`. **Three answers, one app.**

This is the kind of bug that doesn't crash — it just costs more money than it should, or runs against a model with a different output style than your prompts were tuned for, and you spend a week debugging "why are cards weirdly formatted in path B but not A" before noticing.

CORS and timeouts have the same problem (visible in `backend/main.py:54-59` and the `httpx.Timeout(600.0, connect=5.0)` in three places of `llm_interface.py`).

M3 of the ROADMAP is precisely this fix.

---

## The anti-pattern

```python
# scattered defaults
class LLMInterface:
    def _call_openai(self, prompt, system_prompt, **kwargs):
        params = {**self.config, **kwargs}
        response = self.client.chat.completions.create(
            model=params.get("model", "gpt-4"),         # default here
            temperature=params.get("temperature", 0.3), # and here
            max_tokens=params.get("max_tokens", 1000),  # and here
            ...
        )

    def _call_anthropic(self, prompt, system_prompt, **kwargs):
        params = {**self.config, **kwargs}
        response = self.client.messages.create(
            model=params.get("model", "claude-3-opus-20240229"),  # different default!
            ...
        )

# meanwhile in main.py
app.add_middleware(CORSMiddleware, allow_origins=[
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
])
```

Why it's bad:

1. **Duplication drift.** Three places say "the openai default model"; they'll disagree by the third refactor.
2. **No discoverability.** A new contributor reading `config/settings.py` thinks they know all the configurable knobs. They don't — there are inline defaults that override the file.
3. **Hard to test.** Tests that want to "use a fake model" must monkeypatch every site, not flip one config flag.
4. **Hard to deploy.** Promoting "claude-sonnet-4-7" requires `git grep claude-sonnet-4-5` and editing every match. Easy to miss one.
5. **CORS in code, not env.** Your local dev origin lives in production source. To add a new origin (a staging URL) you ship code to do what should be a config flip.

---

## The recommended pattern

**One file owns every configurable value. Code reads from that file. Defaults exist only in that file.**

```python
# config/settings.py — extended for M3

import os
from pathlib import Path

# ... existing path / API-key code ...

DEFAULT_LLM_PROVIDER = os.getenv("DEFAULT_LLM_PROVIDER", "anthropic")

# Models: declared once here.
LLM_CONFIG = {
    "openai": {
        "model": os.getenv("OPENAI_MODEL", "gpt-4o"),
        "temperature": 0,
        "max_tokens": 4096,
    },
    "anthropic": {
        "model": os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5"),
        "temperature": 0,
        "max_tokens": 32768,
    },
}

# Timeouts: declared once here.
LLM_REQUEST_TIMEOUT_SECONDS = int(os.getenv("LLM_REQUEST_TIMEOUT_SECONDS", "600"))
LLM_CONNECT_TIMEOUT_SECONDS = int(os.getenv("LLM_CONNECT_TIMEOUT_SECONDS", "5"))

# CORS: env-driven, comma-separated, with sensible default.
_DEFAULT_CORS = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000,http://127.0.0.1:3000"
CORS_ALLOWED_ORIGINS = [
    o.strip() for o in os.getenv("CORS_ALLOWED_ORIGINS", _DEFAULT_CORS).split(",") if o.strip()
]
```

Then code reads from there:

```python
# modules/llm_interface.py — post M3
from config.settings import LLM_CONFIG, LLM_REQUEST_TIMEOUT_SECONDS, LLM_CONNECT_TIMEOUT_SECONDS

class LLMInterface:
    def _call_openai(self, prompt, system_prompt, **kwargs):
        params = {**self.config, **kwargs}
        response = self.client.chat.completions.create(
            model=params["model"],          # no default here
            temperature=params["temperature"],
            max_tokens=params["max_tokens"],
            ...
        )
```

```python
# backend/main.py — post M3
from config.settings import CORS_ALLOWED_ORIGINS

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ALLOWED_ORIGINS,
    ...
)
```

```python
# modules/llm_interface.py — timeouts
timeout=httpx.Timeout(
    LLM_REQUEST_TIMEOUT_SECONDS,
    connect=LLM_CONNECT_TIMEOUT_SECONDS,
),
```

### `.env.template` documents the schema

```
# .env.template
ANTHROPIC_API_KEY=
OPENAI_API_KEY=

# Override default models if you want a specific version.
# Defaults: gpt-4o for openai, claude-sonnet-4-5 for anthropic.
# OPENAI_MODEL=gpt-4o
# ANTHROPIC_MODEL=claude-sonnet-4-5

# Comma-separated list of allowed CORS origins.
# Default covers local dev (Vite + Docker frontend).
# Set explicitly in staging/prod.
# CORS_ALLOWED_ORIGINS=https://staging.example.com,https://app.example.com

# LLM timeouts (seconds).
# LLM_REQUEST_TIMEOUT_SECONDS=600
# LLM_CONNECT_TIMEOUT_SECONDS=5
```

The `.env.template` is the schema documentation. Anyone who wants to know "what env vars affect this app?" reads exactly one file and gets the complete answer with sensible defaults shown.

---

## Verifying the pattern holds

A simple test: `git grep -n '"gpt-4o"'` should return matches **only** in `config/settings.py`, tests, and docs. Any match in `modules/`, `backend/`, or `frontend/` is a defect.

The M3 acceptance criterion encodes this:

> Searching the project for the literal strings `gpt-4`, `claude-3-opus-20240229`, `claude-sonnet-4-5-20250514` returns matches only in `config/settings.py`, tests, and docs.

You can build this into CI:

```bash
# scripts/check-no-magic-strings.sh
#!/bin/bash
set -e
forbidden=("gpt-4o" "claude-sonnet-4-5" "claude-3-opus")
for pattern in "${forbidden[@]}"; do
    matches=$(grep -rn --exclude-dir=tests --exclude-dir=docs --exclude=settings.py --exclude=.env.template "$pattern" --include="*.py" .)
    if [ -n "$matches" ]; then
        echo "ERROR: '$pattern' found outside config/:"
        echo "$matches"
        exit 1
    fi
done
```

Run in CI; PRs that introduce a new magic string fail before review.

---

## When to upgrade to `pydantic-settings` (the Elevate item)

`os.getenv("FOO", "default")` works but doesn't validate. Set `MAX_TOKENS=abc` and the error appears only at the point of use, not at startup.

`pydantic-settings` solves this:

```python
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

class LLMSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="LLM_")

    request_timeout_seconds: int = Field(default=600, gt=0)
    connect_timeout_seconds: int = Field(default=5, gt=0)
    default_provider: Literal["openai", "anthropic"] = "anthropic"

llm_settings = LLMSettings()
# At import time: validates types, raises clear error if anything is wrong
```

Benefits:
- Validation at startup, not at first call.
- Auto-`.env` loading.
- Discoverable schema (`LLMSettings.model_fields` lists every variable).
- Type-safe access (`llm_settings.request_timeout_seconds: int` not `str | None`).

Drawback: one more dependency, slightly heavier import. The ROADMAP defaults to `naive-first` (stick with `os.getenv` for M3) and revisits this only if config bugs become a recurring pain.

---

## The rule of thumb

If a value is:
- A model name → `config/settings.py`
- A timeout → `config/settings.py`
- A URL the deployment can vary → `config/settings.py`, env-driven
- A path → `config/settings.py`, env-overridable
- A literal that varies between environments → `config/settings.py`, env-driven

If a value is:
- A protocol-level constant (HTTP status 200, JSON null) → keep inline; it's not "config."
- A semantically-meaningful magic number used once (the integer `42` representing "max retries" appearing in exactly one function) → consider naming it locally, but you don't need to env-drive it.

The boundary is "would a sysadmin want to change this without redeploying?" → settings. Otherwise → inline.

---

## Common Mistakes

- **Reading env vars directly in business logic.** `os.getenv` should appear only in `config/settings.py`. Everywhere else, import the resolved value.
- **Splitting config across multiple modules.** "There's a `config.py` AND an `env.py` AND constants in `app.py`" is the start of the same drift problem you were trying to solve.
- **Using `from config.settings import *`.** Hides where values come from. Always explicit imports.
- **Treating `.env.template` as optional.** It's the schema. Update it when you add a new env var, in the same PR.
- **Checking in `.env`.** `.env` is your local secrets; `.env.template` is the public schema. Different files. Never commit the first.

---

## References

- The classic talk on config-as-code: https://12factor.net/config
- Pydantic Settings: https://docs.pydantic.dev/latest/concepts/pydantic_settings/

This codebase's relevant files:

- `config/settings.py` (the canonical home)
- `modules/llm_interface.py` (today: scattered defaults; post-M3: clean imports)
- `backend/main.py:54-59` (CORS — moved to settings post-M3)
- `.env.template` (schema doc — updated as part of M3)
