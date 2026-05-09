# Best Practice 04 — Structured Logging

**No `print()` in application code. Every log line goes through `logging.getLogger(__name__)`. Configure handlers and formatters once at startup, in `LOGGING_CONFIG`.**

---

## Why this matters in flashcardGenerator

The codebase has six `print()` calls in places where they should be `logger.info()`:

- `backend/main.py:28` — `print(f"Recovered {len(stuck)} stuck session(s)...")`
- `backend/db/database.py:48, 50, 53, 55, 61, 77` — five migration messages

These bypass the configured logging system. They go to stderr only, never to `logs/app.log` (where `LOGGING_CONFIG` would route them). When you're debugging "why didn't migrations run?" three months later, those messages aren't in the log file — gone with the docker container.

Worse: `LOGGING_CONFIG` is defined in `config/settings.py:95` but **not loaded** in `backend/main.py`. Only `cli.py:18` calls `logging.config.dictConfig(LOGGING_CONFIG)`. So the FastAPI app's `logger.info(...)` calls don't go to `logs/app.log` either — they go to whatever uvicorn's default handler does. The configuration exists but is unwired.

M4 of the ROADMAP is the fix: load `LOGGING_CONFIG` in the FastAPI lifespan, replace all `print()` with `logger.*()`.

---

## The anti-pattern

```python
# backend/main.py:28
def recover_stuck_sessions():
    db = SessionLocal()
    try:
        stuck = db.query(DBSession).filter(...).all()
        for session in stuck:
            session.status = SessionStatus.FAILED.value
        if stuck:
            db.commit()
            print(f"Recovered {len(stuck)} stuck session(s) from 'processing' to 'failed'")
    finally:
        db.close()
```

Why it's bad:

1. **No log file.** `print` goes to stdout (or stderr in some configs). `LOGGING_CONFIG`'s file handler (`logs/app.log`) misses it.
2. **No level.** Was that `INFO`, `WARNING`, `ERROR`? The next person grep-ing the logs has no idea.
3. **No context.** No timestamp, no module name, no thread ID. In a multi-request log file, you can't tell which session triggered the message.
4. **Can't filter.** You can't crank up DEBUG for one module without flooding the others. With `logging`, you can.
5. **Bypasses production routing.** In Docker, you may want logs to ship to a central aggregator. Stdlib logging integrates; `print` doesn't.

---

## The recommended pattern

### Step 1: get a logger per module

```python
# at the top of any backend or module file
import logging
logger = logging.getLogger(__name__)  # __name__ resolves to the module path
```

`__name__` is e.g. `"backend.services.session_service"`. The logging system uses dotted names hierarchically — `backend.services.*` can be configured as a unit.

### Step 2: log at appropriate levels

| Level | Use for |
|-------|---------|
| `DEBUG` | Variable values, control-flow trace ("entered function X with args Y") — verbose; off in prod |
| `INFO` | Normal operational events ("Recovered N stuck sessions", "Generated M cards", "User uploaded file X") |
| `WARNING` | Unexpected but recoverable ("Retry 3/5 in 4s", "Falling back to text extraction") |
| `ERROR` | Operation failed but app continues ("Session N failed with: ...") |
| `CRITICAL` | App can't continue ("init_db failed: out of disk space") |

```python
# replacement for the print() in main.py
def recover_stuck_sessions():
    db = SessionLocal()
    try:
        stuck = db.query(DBSession).filter(
            DBSession.status == SessionStatus.PROCESSING.value
        ).all()
        for session in stuck:
            session.status = SessionStatus.FAILED.value
        if stuck:
            db.commit()
            logger.info(f"Recovered {len(stuck)} stuck session(s) from 'processing' to 'failed'")
    finally:
        db.close()
```

### Step 3: configure once at startup — module-load, not lifespan

```python
# backend/main.py — what M4 actually shipped (commit 7e6bcd9)
import logging.config

from config.settings import LOGGING_CONFIG

# Configure logging at module load — BEFORE any imports below or any
# logger.* call during app construction or route registration. If you
# wait for the lifespan context manager, the messages emitted while
# routers are being imported / mounted go to whatever uvicorn's default
# handler is — never to logs/app.log.
logging.config.dictConfig(LOGGING_CONFIG)

logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Startup begin")
    init_db()
    seed_initial_prompts()
    recover_stuck_sessions()
    logger.info("Startup complete")
    yield
```

`config/settings.py:95-122` already has a sensible config — it sends INFO+ to stdout and DEBUG+ to `logs/app.log`. M4 wired it in at module-load time, deliberately above the lifespan handler.

> **Why module-load, not lifespan?** Anything that emits a log record between module import and the first request — `init_db` running at startup, third-party loggers warming up, route decorators logging — happens *before* the lifespan body executes. If `dictConfig` is in the lifespan body, those records bypass `LOGGING_CONFIG`. Module-load placement guarantees every record from this process goes through the configured handlers. The trade-off: you're doing config work as a side-effect of `import backend.main`. For test code that imports the module without starting the server, that side-effect is fine (logging is idempotent and silent until used) — verified during M4 by running `python -c "import backend.main"` and seeing the file handler activate.

### The current `LOGGING_CONFIG`:

```python
LOGGING_CONFIG = {
    "version": 1,
    "formatters": {
        "standard": {"format": "%(asctime)s - %(name)s - %(levelname)s - %(message)s"},
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "level": "INFO",
            "formatter": "standard",
            "stream": "ext://sys.stdout",
        },
        "file": {
            "class": "logging.FileHandler",
            "level": "DEBUG",
            "formatter": "standard",
            "filename": str(ROOT_DIR / "logs" / "app.log"),
            "mode": "a",
        },
    },
    "loggers": {
        "": {  # root logger
            "handlers": ["console", "file"],
            "level": "DEBUG",
            "propagate": True,
        }
    },
}
```

What's good:
- Two handlers — stdout for ops, file for archival.
- Different levels — INFO+ on console (humans), DEBUG+ on file (post-hoc debugging).
- Root logger configured — every module's logger inherits.

What's missing (acceptable for current scope):
- No log rotation. `app.log` grows forever; for a single-user app this is fine, for production you'd add `RotatingFileHandler`.
- Plain text format. JSON would be better for log aggregation (next concept below).

---

## The next-level pattern: structured (key-value) logging

Stdlib logging makes string interpolation easy and structured fields hard. Look at this typical line:

```python
logger.info(f"Card {card.id} approved by user in session {session.id}")
```

Output:

```
2024-05-09 09:32:14 - backend.api.v1.cards - INFO - Card 47 approved by user in session 12
```

To filter for session 12, you grep. To count approvals per session, you write awk. To plot approval rate over time, you parse this string in 100 ways.

Compare structured:

```python
logger.info("card.approved", extra={"card_id": card.id, "session_id": session.id})
```

With a JSON formatter:

```json
{"timestamp": "2024-05-09T09:32:14Z", "logger": "backend.api.v1.cards", "level": "INFO", "event": "card.approved", "card_id": 47, "session_id": 12}
```

Now: `jq 'select(.session_id == 12)' app.log` filters trivially. `jq 'select(.event == "card.approved")' | wc -l` counts.

The ROADMAP's Elevate item points at `structlog` for this:

```python
import structlog

logger = structlog.get_logger()

logger.info("card.approved", card_id=card.id, session_id=session.id)
```

`structlog` outputs JSON by default in production, pretty-prints in development. Plus context binding:

```python
log = logger.bind(session_id=session.id, request_id=request_id)
log.info("processing.started")
log.info("processing.llm_call", model="claude-sonnet-4-5")
log.info("processing.complete", cards=len(cards))
# every line carries session_id and request_id automatically
```

Decision: M4 lands stdlib logging (already configured). Adopt `structlog` only if log debugging becomes a recurring pain. Premature for current scope.

---

## What to log

The events that matter for flashcardGenerator:

```python
# session_service.py
logger.info(f"Session {session_id} starting card generation: provider={session.llm_provider}, native_pdf={use_native_pdf}")
logger.info(f"Session {session_id} generated {len(cards)} cards in {elapsed_s:.1f}s")
logger.error(f"Session {session_id} failed: {type(e).__name__}: {e}", exc_info=True)

# llm_interface.py (post-M2 with retry)
logger.warning(f"LLM rate limited; retry {attempt}/{max} in {delay:.1f}s")

# api/v1/sessions.py
logger.info(f"Upload received: filename={file.filename}, size={size_bytes}, provider={llm_provider}")

# prompt_evolution_service.py
logger.info(f"Evolution analysis: session={session_id}, rejections={n_rejected}, suggestion_id={suggestion.id}")
```

Pattern: one line per state-change moment ("started", "succeeded", "failed"), with enough context to answer the next question without reading the code.

`exc_info=True` includes the full traceback in the log record. Use it on `logger.error` calls when wrapping caught exceptions.

---

## What NOT to log

- **Secrets**: API keys, user passwords, JWT tokens, full PDF contents (potentially confidential). At minimum redact:

  ```python
  logger.info(f"Initialized with key: {api_key[:4]}...{api_key[-4:]}")
  ```

  Better: don't log the key at all. Log only "API key configured" / "API key missing."
- **Per-row noise**: A loop logging 1000 cards inserted is 1000 useless lines. Log "inserted 1000 cards" once at the end.
- **Trivially-derivable info**: Don't log "`session.status = ready`" if you could query the DB. Log the **transition**, not the state.

---

## Putting it together: full M4 logging refactor

Step 1: wire `LOGGING_CONFIG` in `backend/main.py` at **module load**, not in the lifespan body. Reasoning above (Step 3 of "The recommended pattern").

```python
# backend/main.py
import logging.config

from config.settings import LOGGING_CONFIG

# Module-load, before any other imports that may emit log records.
logging.config.dictConfig(LOGGING_CONFIG)

logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Startup begin")
    init_db()
    seed_initial_prompts()
    recover_stuck_sessions()
    logger.info("Startup complete")
    yield
    logger.info("Shutting down")
```

Step 2: replace every `print()` with the appropriate logger call.

```bash
$ grep -rn 'print(' backend/ modules/ utils/
backend/main.py:28: print(f"Recovered {len(stuck)} stuck session(s)...")
backend/db/database.py:48: print("Adding source_type column to sessions table...")
backend/db/database.py:50: print("Migration complete: source_type column added")
... (5 total in db.py)
```

Each becomes:

```python
logger.info("Recovered %d stuck session(s) from 'processing' to 'failed'", len(stuck))
logger.info("Adding source_type column to sessions table")
```

Note the `%s`/`%d` format strings instead of f-strings: stdlib logging defers the formatting until the message is actually emitted. If the level is INFO and you log a DEBUG, the f-string would still construct the string. Saves tiny CPU cycles in tight loops; mostly stylistic.

Step 3: verify.

```bash
# acceptance criterion from M4
$ grep -rn 'print(' backend/ modules/ utils/
# should return 0 hits

# manually run uvicorn, see that logs go to BOTH stdout AND logs/app.log
$ uv run uvicorn backend.main:app --reload
2024-05-09 09:32:14 - backend.main - INFO - Starting flashcardGenerator backend
$ tail logs/app.log
2024-05-09 09:32:14 - backend.main - INFO - Starting flashcardGenerator backend
```

If only one of those two appears, the dictConfig didn't load.

### Skip a step?

- **Skip step 1 (loading dictConfig)**: every `logger.info` goes to wherever uvicorn defaults — usually only console, never `logs/app.log`. The file is empty. The config is dead code.
- **Skip step 2 (replacing print)**: those messages are still console-only. You can't query "did the session-recovery run today?" from log files.
- **Skip step 3 (verification)**: you'll think you fixed it. You didn't. Two months later you can't find a critical event in the log file.

---

## Common Mistakes

- **`print()` in modules.** Even if it works locally, it doesn't follow your config.
- **`logging.info(...)` instead of `logger.info(...)`**. `logging.info` uses the root logger; `logger.info` uses *your* module's logger. The latter shows the module name in the output, which is what you want for debugging.
- **`logger.error(e)` (passing the exception object)**. Calls `str(e)` and loses the traceback. Use `logger.exception("description")` (auto-includes traceback) or `logger.error("...", exc_info=True)`.
- **Configuring logging inside the route handler.** `dictConfig` is a global side effect. Call it once at startup. Calling it per request is a bug.
- **Using both `print()` and `logger.*` in the same module.** Inconsistency makes log gathering unreliable. Pick one (logger) and stick with it.
- **Logging at INFO inside tight loops.** "Generated card 1", "Generated card 2", ... 1000 lines of noise. Log boundaries, not steps.
- **Forgetting that `logging.getLogger("foo")` returns the same instance every time.** It's idempotent — fine to call inside functions, but conventionally module-level.

---

## References

- Python logging cookbook: https://docs.python.org/3/howto/logging-cookbook.html
- Logging tutorial: https://docs.python.org/3/howto/logging.html
- structlog: https://www.structlog.org/
- 12-Factor logs: https://12factor.net/logs

This codebase's relevant files:

- `config/settings.py:95-122` (the `LOGGING_CONFIG` dict, currently unwired)
- `backend/main.py:17-30` (the `print()` to replace)
- `backend/db/database.py:48, 50, 53, 55, 61, 77` (the migration `print()`s to replace)
- `cli.py:18` (the one place `dictConfig` is currently called)
