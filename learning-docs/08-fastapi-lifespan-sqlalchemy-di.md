# 08 — FastAPI Lifespan, SQLAlchemy Sessions, and Dependency Injection

The plumbing that holds the backend together: the lifespan context manager (`backend/main.py:33`), the `SessionLocal`/`get_db` pair (`backend/db/database.py`), and FastAPI's `Depends(get_db)` pattern (`backend/api/v1/sessions.py`). These three patterns are how every well-built FastAPI app handles startup, persistence, and request scoping. Understanding them lets you reason about subtle questions: "why does my background task close the request DB session?", "where does the table-create migration run?", "why can't I just import `db = SessionLocal()` at module level?"

---

## Why this matters

The roadmap's M2-M5 refactors all touch persistence in some way. M5 specifically calls for `app.dependency_overrides` to swap in a test DB — that only works if you understand what the dependency *is* in the first place. Lifespan, sessions, and DI are FastAPI's contract; if you treat them as black boxes, you'll write code that "happens to work" until it doesn't.

The signal you've internalized this: when someone asks "why is the DB session closed when my background task runs?", you can answer in one sentence.

---

## Concept 1: the FastAPI lifespan

```python
# backend/main.py:33
@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    init_db()
    seed_initial_prompts()
    recover_stuck_sessions()
    yield
    # Shutdown (nothing to do)

app = FastAPI(
    title="Flashcard Generator API",
    lifespan=lifespan,
)
```

`@asynccontextmanager` (from `contextlib`) turns an async generator function into an async context manager. The `yield` separates startup (above) from shutdown (below). Pass it to `FastAPI(lifespan=...)` and FastAPI runs the startup code once, then enters the `yield` (the app accepts requests), and on shutdown runs the post-yield code once.

### Why this replaces `@app.on_event("startup")`

The decorator-based form is deprecated. Lifespan is the recommended replacement because:

1. **Single function for both startup and shutdown.** Easier to keep paired (e.g., open a connection pool, close it).
2. **Async-context-manager-shaped state.** Whatever you compute in startup can be passed to shutdown via local variables.
3. **Composable.** You can stack lifespans by chaining `async with` blocks.

Concrete example: opening and closing a global HTTP client:

```python
@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.http = httpx.AsyncClient(timeout=30.0)
    init_db()
    seed_initial_prompts()
    recover_stuck_sessions()
    yield
    await app.state.http.aclose()  # runs on shutdown
```

`app.state` is a per-app namespace that survives across requests.

### Failure modes

If anything before `yield` raises, FastAPI **refuses to start**. This is good — `init_db()` failing means the app can't possibly serve requests, so failing fast is correct. The current code uses no `try/except` here and that's deliberate.

If `recover_stuck_sessions` raises, `seed_initial_prompts` already committed; you'll restart and re-run both. They must be idempotent. (`init_db` is — `Base.metadata.create_all` is no-op if tables exist. `seed_initial_prompts` checks for existing prompts before inserting.)

---

## Concept 2: SQLAlchemy `Engine` vs `Session` vs `sessionmaker`

This trips up everyone learning SQLAlchemy. Three different things; three different lifetimes.

```python
# backend/db/database.py
engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False, "timeout": 30},
    echo=False,
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
```

| Object | What it is | Lifetime | How many |
|--------|-----------|----------|----------|
| `engine` | Connection pool + dialect + URL | Whole process | One global |
| `SessionLocal` | Factory — `SessionLocal()` returns a new Session | Whole process | One global |
| `Session` (instance) | Unit of work — open transaction, identity map of loaded objects | One request OR one background task OR one CLI invocation | Many |

The pattern: **`engine` is shared; `Session` instances are created per logical unit of work and closed at the end.**

For SQLite, `connect_args={"check_same_thread": False}` is required — without it, SQLite's default safety check forbids using a connection from a thread other than the one that created it, which `BackgroundTasks` (different thread) would trigger.

`timeout: 30` means: if SQLite is locked (another writer), wait up to 30s for the lock instead of failing immediately. Sensible for a single-process app; a multi-process app would need a different DB anyway.

---

## Concept 3: the `get_db` generator dependency

```python
# backend/db/database.py:27
def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
```

A function that yields once and cleans up in `finally` is FastAPI's signal for **a per-request resource**. FastAPI calls `next(get_db())`, passes the yielded value to the route handler, and on response completion calls the generator one more time — running the `finally` block to close the session.

In the route:

```python
# backend/api/v1/sessions.py:62
@router.post("/", response_model=SessionResponse)
async def upload_pdf(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    llm_provider: str = "openai",
    db: Session = Depends(get_db),
):
    ...
```

`Depends(get_db)` tells FastAPI: "for this parameter, call `get_db` and inject the result." The `db` you receive is alive only for the duration of this request handler. By the time the HTTP response is being sent, `db.close()` has been called.

### Why this matters for `BackgroundTasks`

```python
# inside the route handler
background_tasks.add_task(process_pdf_and_generate_cards, session.id)
```

`process_pdf_and_generate_cards` runs *after* the response is returned. If that function tried to use the `db` from the request, it would try to use a closed session — `sqlalchemy.exc.ResourceClosedError`.

The fix in the codebase (line 83 of `session_service.py`):

```python
def process_pdf_and_generate_cards(session_id: int, db: Session | None = None) -> None:
    db = SessionLocal()  # <-- new session for the background task
    try:
        ...
    finally:
        db.close()
```

The function signature takes a `db: Session | None = None` parameter that's marked deprecated in the docstring — it was a leftover from a refactor. The right pattern is exactly what's there: ignore the param, open `SessionLocal()` directly.

---

## Concept 4: `autocommit=False` and explicit `db.commit()`

```python
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
```

`autocommit=False` (the default in modern SQLAlchemy) means: changes are not persisted until you call `db.commit()`. Until then they're in an in-memory pending state for that session.

`autoflush=False` means: queries don't trigger a flush of pending changes. Without this, calling `db.query(...)` after `db.add(...)` would auto-flush and you'd see your own pending writes. Disabling it gives more predictable read behavior — your queries see what's persisted, not what's in your transaction.

The trade-off: you must remember to commit. The pattern across the services is:

```python
session.status = SessionStatus.READY.value
db.commit()
db.refresh(session)  # re-load from DB to get any DB-side changes (auto IDs, defaults)
```

`db.refresh(obj)` is what populates `obj.id` after `db.add(obj); db.commit()` — until refresh, the instance has whatever client-side defaults you provided (`id=None` for autoincrement keys).

---

## Concept 5: dependency overrides for testing

`Depends(get_db)` is a runtime dispatch. FastAPI looks up `get_db` in `app.dependency_overrides`; if there's an override, use that; else use the original.

```python
# tests/conftest.py
from backend.db.database import get_db

def override_get_db():
    yield test_session  # from a fixture

app.dependency_overrides[get_db] = override_get_db
```

Now route tests via `TestClient` use the test DB without any monkeypatching of the production code. After the test:

```python
app.dependency_overrides.clear()
```

is essential. If you skip this, the next test inherits your override and its DB state, leading to mysterious cross-test failures.

This is **only** possible because the dependency is named (`get_db`), not constructed inline. Every place that needs a DB session goes through `Depends(get_db)`. M5 testing depends on this discipline being preserved.

---

## Putting it together: a single request, traced through the stack

Imagine `POST /api/v1/sessions/upload-with-pages` with a PDF.

1. **FastAPI** receives the request. It checks the route's signature: `db: Session = Depends(get_db)`.
2. **`Depends(get_db)`** machinery calls `next(get_db())`. Inside, `SessionLocal()` creates a new `Session` bound to the global `engine`. The session is yielded.
3. **Route handler runs** with `db` as the live session. It saves the file, calls `create_session(db, ...)` which does `db.add(...)` + `db.commit()` + `db.refresh(session)`.
4. **Background task scheduled** with `background_tasks.add_task(process_pdf_and_generate_cards, session.id)` — note we pass the **integer ID**, not the SQLAlchemy object.
5. **Response returned** to client. FastAPI calls `next(get_db())` again to advance past the `yield`, hitting the `finally: db.close()`. The Session is closed; its connection is returned to the engine's pool.
6. **Response sent**. FastAPI now starts running `background_tasks` items.
7. **`process_pdf_and_generate_cards(session_id=47)`** opens its own `SessionLocal()` — a fresh Session bound to the same global engine, fresh connection from the pool. Re-fetches the session row by ID (the original SQLAlchemy object from step 3 is detached and unusable anyway).
8. **LLM work happens.** Card rows inserted, status updated, commits called.
9. **Background task ends**, its `finally: db.close()` runs.

Skip step 4 (pass the SQLAlchemy session-object instead of the ID) and your background task tries to use a detached object, getting `DetachedInstanceError` whenever it accesses a relationship. The fix is always: pass the ID, re-fetch in the new session.

Skip step 7 (try to use the request's `db` somehow) and you get `ResourceClosedError`. The principle: a SQLAlchemy `Session` is a unit of work, and units of work do not cross logical boundaries.

### Common pitfall: module-level `db = SessionLocal()`

Tempting:

```python
# DON'T DO THIS
from backend.db.database import SessionLocal
db = SessionLocal()  # module-level

def some_function():
    return db.query(Card).all()
```

Why it's wrong: `db` lives forever, holds a connection forever, gets stale (open transaction never commits, never sees other writers' changes), and breaks completely under concurrent requests. The whole point of `Session` per logical unit is to bound the transaction.

Always: open a session at the top of the unit of work, close at the bottom.

---

## Concept 6: `LOGGING_CONFIG` and lifespan

`config/settings.py:95` defines a `LOGGING_CONFIG` dict for `logging.config.dictConfig()`. But searching `backend/main.py` shows it isn't loaded at startup. The `cli.py` script loads it (line 18) but the FastAPI app doesn't. M4 calls this out.

The right fix in lifespan:

```python
import logging.config
from config.settings import LOGGING_CONFIG

@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.config.dictConfig(LOGGING_CONFIG)
    init_db()
    seed_initial_prompts()
    recover_stuck_sessions()
    yield
```

Now `logger = logging.getLogger(__name__)` calls anywhere in the backend pick up the configured handlers (console + file). Without this, FastAPI's default `uvicorn` logger handles everything and your `logger.info(...)` calls go to stderr instead of `logs/app.log`.

The `recover_stuck_sessions` function currently uses `print(...)` (line 28); after M4 it should use `logger.info(...)`. That refactor only makes sense once `LOGGING_CONFIG` is actually loaded.

---

## Concept 7: WAL mode for concurrent reads

```python
# backend/db/database.py:80
def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    with engine.connect() as conn:
        conn.execute(text("PRAGMA journal_mode=WAL"))
        conn.commit()
    run_migrations()
```

WAL (Write-Ahead Logging) is a SQLite journal mode that allows readers to keep reading while a writer is active. Default mode (`DELETE`) blocks readers during writes. For an app with concurrent uploads + frontend polling, WAL is required.

This PRAGMA persists in the database file — once set, it stays set. Setting it again on every startup is harmless but redundant; it's done because explicitly stating intent in code is more discoverable than relying on a stored setting.

---

## Common Mistakes

- **Using `@app.on_event("startup")`.** Deprecated; use `lifespan`.
- **Forgetting `connect_args={"check_same_thread": False}` on SQLite.** Backgrounds tasks and any threaded use immediately error.
- **Sharing a `Session` instance across requests.** Stale data, deadlocks, inconsistency. Always per-unit-of-work.
- **Passing SQLAlchemy objects to `BackgroundTasks`.** Use IDs and re-fetch.
- **Mocking `Session` in route tests instead of overriding `get_db`.** Brittle; don't.
- **Calling `db.commit()` in the route, then trusting the row exists for the background task.** That works only if the commit completed before scheduling — always do `db.commit()` then `db.refresh(obj)` then `background_tasks.add_task(..., obj.id)` in that order.
- **Forgetting `app.dependency_overrides.clear()`** in test teardown.
- **Wiring `LOGGING_CONFIG` in `cli.py` but not `backend/main.py`.** Logs from the FastAPI app go to a different place than logs from the CLI; debugging is needlessly hard. M4 fixes this.

---

## References

- FastAPI Lifespan: https://fastapi.tiangolo.com/advanced/events/
- FastAPI Dependencies: https://fastapi.tiangolo.com/tutorial/dependencies/
- FastAPI Testing dependencies: https://fastapi.tiangolo.com/advanced/testing-dependencies/
- SQLAlchemy session basics: https://docs.sqlalchemy.org/en/20/orm/session_basics.html
- SQLAlchemy connection pooling: https://docs.sqlalchemy.org/en/20/core/pooling.html
- SQLite WAL mode: https://www.sqlite.org/wal.html

Source files:

- `backend/main.py:33-49` (lifespan)
- `backend/db/database.py:27-91` (engine, SessionLocal, get_db, migrations)
- `backend/api/v1/sessions.py:57-80` (DI in a route)
- `backend/services/session_service.py:72-115` (background task with own Session)
