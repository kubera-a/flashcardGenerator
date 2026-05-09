# Best Practice 05 — Test Fixtures and the conftest.py Discipline

**Shared test setup lives in `conftest.py`. Each fixture is small, scoped function-by-default, and tears itself down. Tests take fixtures as parameters; pytest wires them automatically.**

---

## Why this matters in flashcardGenerator

The current test surface is one file (`tests/test_modules.py`) covering a sliver of `modules/`. M5 adds tests for `LLMInterface`, all backend services, all API routes — 10+ test files. Without `conftest.py` discipline, each file re-implements DB setup, mock client setup, FastAPI client setup. Within a month: 10 different conventions, three out-of-sync versions of "set up an in-memory DB," tests that pass for the wrong reason because two test modules' fakes interfere.

Concept doc 06 shows the technical pattern. This doc covers the discipline: when to add a fixture, where to put it, when to scope it, how to keep `conftest.py` from becoming the next 867-line file.

---

## The anti-pattern

```python
# tests/test_session_service.py
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from unittest.mock import MagicMock

def test_create_session():
    # set up DB inline
    engine = create_engine("sqlite:///:memory:")
    from backend.db.models import Base
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()

    # set up mock LLM inline
    fake = MagicMock()
    fake.messages.create.return_value = MagicMock(content=[MagicMock(text='{"cards": []}')])

    # actual test
    from backend.services.session_service import create_session
    session = create_session(db, "test.pdf", "/tmp/test.pdf")
    assert session.id is not None

    # cleanup (forgotten? leaks)
    db.close()
```

```python
# tests/test_card_service.py
# 50 more lines of identical setup
```

Why it's bad:

1. **Setup duplication.** Same DB-creation code in every file. Drifts.
2. **No teardown contract.** Forgot to close the session? The next test in the same process inherits it.
3. **Hard to read tests.** You scroll past 30 lines of setup to find the 3-line test.
4. **Hard to change setup.** Add `WAL` mode to the test DB? Edit 10 files.
5. **Implicit dependencies.** A test that uses two mocks needs both initialized. With inline setup, you copy-paste that initialization.

---

## The recommended pattern

### Step 1: `tests/conftest.py` is the home for shared fixtures

Pytest auto-discovers `conftest.py` files. Any test file under `tests/` automatically sees fixtures defined in `tests/conftest.py`. No imports needed.

```python
# tests/conftest.py
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from unittest.mock import MagicMock

from backend.db.database import get_db
from backend.db.models import Base
from backend.main import app


@pytest.fixture(scope="function")
def db_engine():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    yield engine
    engine.dispose()


@pytest.fixture(scope="function")
def db_session(db_engine):
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=db_engine)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(scope="function")
def client(db_session):
    def _get_db():
        yield db_session
    app.dependency_overrides[get_db] = _get_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def mock_anthropic(monkeypatch):
    fake = MagicMock()
    fake.messages.create.return_value = MagicMock(
        content=[MagicMock(text='{"cards": []}')]
    )
    monkeypatch.setattr("modules.llm_interface.Anthropic", lambda **_: fake)
    monkeypatch.setattr("config.settings.ANTHROPIC_API_KEY", "test-key")
    return fake
```

### Step 2: tests just take what they need

```python
# tests/services/test_session_service.py
def test_create_session(db_session):
    from backend.services.session_service import create_session
    session = create_session(
        db=db_session,
        filename="test.pdf",
        file_path="/tmp/test.pdf",
        llm_provider="anthropic",
    )
    assert session.id is not None
    assert session.status == "processing"
```

Three lines of setup compressed into one parameter. The test reads as the assertion + the action. The setup logic exists once.

### Step 3: nest `conftest.py` for hierarchical fixtures

Pytest looks up `conftest.py` from the test file's directory upward. So:

```
tests/
├── conftest.py            # global fixtures (db_session, client, mock_anthropic)
├── services/
│   ├── conftest.py        # service-specific fixtures
│   ├── test_card_service.py
│   └── test_session_service.py
└── api/
    ├── conftest.py        # API-route-specific fixtures
    └── test_sessions.py
```

`tests/services/conftest.py`:

```python
import pytest
from backend.db.models import PromptVersion, PromptType

@pytest.fixture
def active_generation_prompt(db_session):
    prompt = PromptVersion(
        version=1,
        prompt_type=PromptType.GENERATION.value,
        is_active=True,
        prompt_text="Generate cards from this content.",
    )
    db_session.add(prompt)
    db_session.commit()
    return prompt
```

Now `tests/services/test_session_service.py` automatically sees `db_session` (from the upper conftest) and `active_generation_prompt` (from the local conftest). No imports.

---

## Choosing scope correctly

| Scope | Created | Use for |
|-------|---------|---------|
| `function` (default) | Once per test | Database sessions, mock clients, anything mutable |
| `class` | Once per test class | Class-grouped tests sharing state |
| `module` | Once per test module file | Read-only setup that's expensive (e.g., loading a fixture file from disk) |
| `session` | Once per pytest run | Truly global, immutable resources (e.g., a test config file) |

**Default to `function`. Scope up only with reason.**

The temptation is `scope="session"` because "the DB is expensive to create." For in-memory SQLite, it isn't — it's microseconds. Function scope ensures **test isolation**: a test that creates session ID 1 doesn't affect the next test's expectations about ID 1.

If you must use a higher scope, use it for fixtures that are read-only or strictly additive:

```python
@pytest.fixture(scope="session")
def sample_pdf_path(tmp_path_factory):
    """Generate one tiny PDF, share across all tests."""
    p = tmp_path_factory.mktemp("data") / "sample.pdf"
    p.write_bytes(b"%PDF-1.4\n%%EOF\n")
    return p
```

This is fine because nothing modifies the file.

---

## Fixture naming

Be specific. `db` is too vague — is it a session, an engine, a URL? Use:

- `db_engine` — the SQLAlchemy `Engine`
- `db_session` — a `Session` instance bound to `db_engine`
- `client` — a FastAPI `TestClient`
- `mock_anthropic` / `mock_openai` — mocked SDK clients
- `sample_pdf` — a `Path` to a generated test PDF
- `active_generation_prompt` — a `PromptVersion` row already inserted

Names should answer "what type is this?" at a glance.

For data fixtures, prefix with the noun:

```python
@pytest.fixture
def card_pending(db_session):
    """A Card row with status='pending'."""
    ...

@pytest.fixture
def card_approved(db_session):
    ...

@pytest.fixture
def cards_mixed(db_session):
    """5 cards: 2 approved, 2 rejected, 1 pending."""
    ...
```

A test reading `def test_export_csv(client, cards_mixed):` instantly conveys the scenario.

---

## Composing fixtures

Fixtures can take other fixtures:

```python
@pytest.fixture
def session_with_cards(db_session, active_generation_prompt):
    s = DBSession(filename="t.pdf", file_path="/tmp/t.pdf",
                  llm_provider="anthropic", source_type="pdf",
                  status="ready", prompt_version_id=active_generation_prompt.id)
    db_session.add(s)
    db_session.commit()
    db_session.refresh(s)

    for i in range(3):
        db_session.add(Card(session_id=s.id, front=f"Q{i}", back=f"A{i}", status="pending"))
    db_session.commit()
    return s
```

Now `def test_finalize(session_with_cards, client):` is a one-liner setup for "I need a session with 3 pending cards."

Compose for common scenarios; don't over-compose. If a fixture name reads like a sentence (`session_with_3_pending_cards_and_an_active_prompt`), it's too specific — split into smaller pieces.

---

## Putting it together: the M5 conftest layout

```
tests/
├── conftest.py
│       └── db_engine, db_session, client, mock_anthropic, mock_openai, no_real_sleep
├── modules/
│   └── test_llm_interface.py
├── services/
│   ├── conftest.py
│   │       └── active_generation_prompt, sample_session, sample_pdf
│   ├── test_card_service.py
│   ├── test_pdf_service.py
│   ├── test_session_service.py
│   ├── test_prompt_evolution_service.py
│   └── test_prompt_service.py
└── api/
    ├── conftest.py
    │       └── (mostly inherits from above; rare overrides)
    ├── test_sessions.py
    ├── test_cards.py
    ├── test_export.py
    ├── test_images.py
    └── test_prompts.py
```

A test in `tests/api/test_cards.py` that needs a session with cards already in it just writes `def test_approve(client, sample_session):` — no setup boilerplate. Pytest walks up from `test_cards.py` → `api/conftest.py` → `tests/conftest.py` → finds everything.

### Skip a step?

- **Skip `tests/conftest.py`**: every test file re-implements `db_session`. By the 5th file you have 4 inconsistent versions.
- **Skip `app.dependency_overrides.clear()` in the `client` fixture teardown**: leaks across tests. The next test runs against your test DB instead of its own.
- **Skip `db_engine.dispose()` in teardown**: leaks SQLite memory. For `:memory:` SQLite this is small, but in CI runs of thousands of tests the leak adds up.
- **Skip `monkeypatch` and use `unittest.mock.patch` decorators**: they work, but pytest-style fixtures compose better. Stick with monkeypatch within fixtures.
- **Use `setup_method` / `teardown_method` (xUnit-style)**: works, but isn't compatible with `monkeypatch` and other pytest features. Prefer fixtures.

---

## When `conftest.py` itself becomes a problem

`conftest.py` can grow unbounded. Healthy conftest is < 200 lines. Past that:

1. **Split by directory.** Move service fixtures to `tests/services/conftest.py`. Move API fixtures to `tests/api/conftest.py`.
2. **Extract data factories.** If you have 10 fixtures generating sessions with different shapes, build one generic factory:
   ```python
   @pytest.fixture
   def make_session(db_session, active_generation_prompt):
       def _make(status="processing", source_type="pdf", n_cards=0):
           s = DBSession(filename="t.pdf", file_path="/tmp/t.pdf",
                         llm_provider="anthropic", source_type=source_type,
                         status=status, prompt_version_id=active_generation_prompt.id)
           db_session.add(s)
           db_session.commit()
           db_session.refresh(s)
           for i in range(n_cards):
               db_session.add(Card(session_id=s.id, front=f"Q{i}", back=f"A{i}", status="pending"))
           db_session.commit()
           return s
       return _make
   ```
   Tests use it: `session = make_session(status="ready", n_cards=5)`.
3. **Document fixtures.** Each fixture has a docstring stating what it sets up and what's been committed:
   ```python
   @pytest.fixture
   def cards_mixed(db_session):
       """5 cards committed: 2 approved, 2 rejected, 1 pending. All for session_id=1."""
       ...
   ```

---

## Common Mistakes

- **Putting fixtures in test files (not `conftest.py`)**. Other tests can't reuse them.
- **Default `scope="session"` for DB**. Tests pollute each other.
- **Forgetting cleanup (`yield ...` without teardown after).** Resources leak across tests, especially app-level overrides.
- **Mocking inside the fixture but not making the mock available**. The fixture should return the mock so tests can assert on it (`mock.assert_called_once()`).
- **Importing `app` at module top of `conftest.py`**. Sometimes circular if `app` itself has fixtures. Lazy-import inside fixture functions if you hit this.
- **Using global fixtures for data that's specific to one test.** "I need a session with 7 cards in a particular state" doesn't deserve a fixture; just construct it inline in that test.
- **Re-implementing pytest's built-ins.** `tmp_path`, `monkeypatch`, `caplog`, `capsys` exist; use them. Custom alternatives are usually wrong.

---

## References

- pytest fixtures: https://docs.pytest.org/en/stable/explanation/fixtures.html
- pytest fixture scopes: https://docs.pytest.org/en/stable/how-to/fixtures.html#fixture-scopes
- pytest factory pattern: https://docs.pytest.org/en/stable/how-to/fixtures.html#factories-as-fixtures
- The classic "fixtures of doom" article: https://hackebrot.github.io/pytest-tricks/

This codebase's relevant files:

- `tests/test_modules.py` (today's only test file — model for the per-module pattern)
- The future `tests/conftest.py` and nested conftests under M5
