# 06 — Pytest Fixtures and Mocking the LLM SDKs

M5 of `ROADMAP.md` aims at ~80% backend test coverage. The two pieces of pytest you need to get there are **fixtures** (especially scoped, especially with `tmp_path` and `monkeypatch`) and **mocking the SDK clients** so tests don't make real network calls.

This doc walks through both, ending with a complete `tests/conftest.py` you could paste into the project as a starting point.

---

## Why this matters

The current test surface is one file (`tests/test_modules.py`) covering `PDFProcessor`, `FlashCard`, partial `AnkiExporter`. Zero tests for `LLMInterface`, backend services, API routes. You can't refactor `session_service.py` (867 lines) confidently without tests; you can't write tests against `LLMInterface` without mocking the SDK clients. M5 is the unblocker for everything after.

The signal you've internalized this: someone says "let's bump the OpenAI SDK version" and your reflex is `uv run pytest` — not "fingers crossed."

---

## Concept 1: a fixture is a function decorated with `@pytest.fixture`

```python
# tests/conftest.py
import pytest

@pytest.fixture
def sample_card():
    return {"front": "Q?", "back": "A."}
```

```python
# tests/test_card.py
def test_uses_card(sample_card):
    assert sample_card["front"] == "Q?"
```

Pytest sees `sample_card` as a parameter, looks for a fixture by that name, calls it, passes the return value. No imports needed if `conftest.py` is in the same directory tree (pytest auto-discovers `conftest.py` upward from each test file).

---

## Concept 2: scope controls how often fixtures run

```python
@pytest.fixture(scope="function")  # default — re-run for every test
def db():
    db = SessionLocal()
    yield db
    db.close()

@pytest.fixture(scope="module")  # once per test module
def expensive_thing():
    return load_300mb_model()

@pytest.fixture(scope="session")  # once per pytest run
def docker_postgres():
    container = start_pg()
    yield container
    container.stop()
```

The `yield` pattern: code before `yield` is setup; code after is teardown. The yielded value is what the test sees.

**For database-backed tests, `scope="function"` is correct.** You want a fresh DB per test so that test order doesn't matter and one test's writes don't poison the next. The cost is "create a fresh DB per test," which sounds expensive but with in-memory SQLite is microseconds.

---

## Concept 3: in-memory SQLite per-test

```python
# tests/conftest.py
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.db.models import Base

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
```

Now any test taking `db_session` gets a fresh, empty database. Use it like:

```python
def test_create_card(db_session):
    card = Card(session_id=1, front="Q", back="A")
    db_session.add(card)
    db_session.commit()
    assert db_session.query(Card).count() == 1
```

The next test's `db_session` is a brand-new in-memory DB. No state leakage.

---

## Concept 4: `monkeypatch` for environment and attribute swaps

`monkeypatch` is a built-in fixture that reverses its changes at test teardown. You don't have to remember to undo anything.

```python
def test_loads_api_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    from config.settings import OPENAI_API_KEY  # already imported, won't re-read
    # ... so for already-imported modules, you patch the attribute directly:
    import config.settings
    monkeypatch.setattr(config.settings, "OPENAI_API_KEY", "test-key")
    ...
```

Common uses:
- `monkeypatch.setenv(name, value)` — set an env var
- `monkeypatch.delenv(name)` — unset
- `monkeypatch.setattr(obj, "attr", value)` — replace any attribute
- `monkeypatch.setattr("module.path.func", replacement)` — string-form, no import needed in test

The key property: **when the test ends, all changes revert**. You'll never write `try/finally` to restore env vars again.

---

## Concept 5: `tmp_path` for filesystem isolation

`tmp_path` is a built-in fixture that gives each test a unique temporary directory.

```python
def test_writes_csv(tmp_path):
    output = tmp_path / "cards.csv"
    write_csv(output, cards=[...])
    assert output.exists()
    assert output.read_text().startswith("front,back")
```

`tmp_path` is a `pathlib.Path` to a directory pytest cleans up at session end. Use it for any test that touches the filesystem.

For a fixture that needs a temporary directory:

```python
@pytest.fixture
def upload_dir(tmp_path):
    d = tmp_path / "uploads"
    d.mkdir()
    return d
```

---

## Concept 6: `MagicMock` and patching SDK clients

The `unittest.mock` module (stdlib) is what you'll use to mock `anthropic.Anthropic` and `openai.OpenAI` clients without ever making a network call.

```python
from unittest.mock import MagicMock

def test_anthropic_returns_card(monkeypatch):
    fake_client = MagicMock()
    fake_client.messages.create.return_value = MagicMock(
        content=[MagicMock(text='{"cards": [{"front": "Q", "back": "A"}]}')]
    )
    monkeypatch.setattr("modules.llm_interface.Anthropic", lambda **_: fake_client)

    from modules.llm_interface import LLMInterface
    llm = LLMInterface(provider="anthropic")
    response = llm._call_anthropic("user prompt", "system prompt")
    assert "cards" in response
    fake_client.messages.create.assert_called_once()
```

What's happening:

1. `MagicMock()` is a magic object that auto-creates child attributes — `fake_client.messages.create` exists without us defining it.
2. `.return_value = MagicMock(content=[MagicMock(text="...")])` shapes the return so it matches Anthropic's actual response object: `response.content[0].text`.
3. `monkeypatch.setattr` replaces the `Anthropic` class in `llm_interface`'s namespace with a lambda that returns our fake. Now `LLMInterface.__init__` calls `Anthropic(api_key=...)` which returns `fake_client`.
4. The test runs `_call_anthropic`, which internally calls `self.client.messages.create(...)`, which returns our pre-shaped mock. Test asserts on the result.
5. `fake_client.messages.create.assert_called_once()` verifies the API was called exactly once (no recursive retry).

### Mocking with side effects (testing the retry logic)

To exercise the rate-limit-then-success path:

```python
import anthropic
from unittest.mock import MagicMock

def test_retries_on_rate_limit(monkeypatch):
    fake_client = MagicMock()
    fake_client.messages.create.side_effect = [
        anthropic.RateLimitError(
            message="Rate limit exceeded",
            response=MagicMock(status_code=429),
            body=None,
        ),
        MagicMock(content=[MagicMock(text='{"cards": []}')]),
    ]
    monkeypatch.setattr("modules.llm_interface.Anthropic", lambda **_: fake_client)
    monkeypatch.setattr("time.sleep", lambda _: None)  # don't actually wait

    from modules.llm_interface import LLMInterface
    llm = LLMInterface(provider="anthropic")
    result = llm._call_anthropic("p", "sp")
    assert result == '{"cards": []}'
    assert fake_client.messages.create.call_count == 2
```

The `side_effect=[RateLimitError, success]` makes the first call raise, the second return successfully — exactly the pattern `ROADMAP.md` calls out as required testing in M5.

The `monkeypatch.setattr("time.sleep", lambda _: None)` is critical — without it, your test sleeps for real.

---

## Concept 7: FastAPI `TestClient` + `dependency_overrides`

For testing API routes, you don't run uvicorn. You use `TestClient` which sends requests through the ASGI layer in-process — fast, deterministic, no port binding.

```python
from fastapi.testclient import TestClient
from backend.main import app
from backend.db.database import get_db

def override_get_db():
    yield test_db_session  # from a fixture

app.dependency_overrides[get_db] = override_get_db

client = TestClient(app)
response = client.post("/api/v1/sessions/", files={"file": ("test.pdf", b"...", "application/pdf")})
assert response.status_code == 200
```

The `dependency_overrides` dict on the FastAPI app maps "the original dependency function" → "your replacement." When a route handler does `db: Session = Depends(get_db)`, FastAPI checks `dependency_overrides` first. This is the clean way to swap a real DB for a test DB without monkeypatching anything.

Make a fixture:

```python
@pytest.fixture
def client(db_session):
    def _get_db():
        yield db_session
    app.dependency_overrides[get_db] = _get_db
    yield TestClient(app)
    app.dependency_overrides.clear()
```

Now every test that takes `client` gets a FastAPI client pointed at a fresh in-memory DB.

---

## Putting it together: a full `tests/conftest.py` for flashcardGenerator

```python
"""Shared test fixtures for flashcardGenerator backend tests."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from unittest.mock import MagicMock

from backend.db.database import get_db
from backend.db.models import Base
from backend.main import app


# ---------- Database fixtures ----------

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


# ---------- FastAPI test client ----------

@pytest.fixture(scope="function")
def client(db_session):
    def _get_db():
        yield db_session
    app.dependency_overrides[get_db] = _get_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


# ---------- LLM SDK mock fixtures ----------

@pytest.fixture
def mock_anthropic_client(monkeypatch):
    """Replace anthropic.Anthropic with a MagicMock; return the mock for assertions."""
    fake = MagicMock()
    fake.messages.create.return_value = MagicMock(
        content=[MagicMock(text='{"cards": [{"front": "Q", "back": "A"}]}')]
    )
    monkeypatch.setattr("modules.llm_interface.Anthropic", lambda **_: fake)
    monkeypatch.setattr("config.settings.ANTHROPIC_API_KEY", "test-anthropic-key")
    return fake


@pytest.fixture
def mock_openai_client(monkeypatch):
    fake = MagicMock()
    fake.chat.completions.create.return_value = MagicMock(
        choices=[MagicMock(message=MagicMock(content='{"cards": [{"front": "Q", "back": "A"}]}'))]
    )
    monkeypatch.setattr("modules.llm_interface.openai.OpenAI", lambda **_: fake)
    monkeypatch.setattr("config.settings.OPENAI_API_KEY", "test-openai-key")
    return fake


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch):
    """Globally short-circuit time.sleep so retry tests don't actually wait."""
    monkeypatch.setattr("time.sleep", lambda _: None)


# ---------- Sample data ----------

@pytest.fixture
def sample_pdf(tmp_path):
    """Write a minimal PDF to a tmp dir; return its Path."""
    pdf = tmp_path / "sample.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")  # not a real PDF but enough for path-based tests
    return pdf
```

Now any test taking `client`, `db_session`, `mock_anthropic_client`, `mock_openai_client`, or `sample_pdf` is set up with no boilerplate. Skipping `tests/conftest.py` (just having one giant test file) means re-doing this setup in every test — and forgetting to `app.dependency_overrides.clear()` somewhere, which leaks test state into the next test in unpredictable ways.

### Worked example test

```python
# tests/test_llm_interface.py
import anthropic
from unittest.mock import MagicMock

def test_anthropic_happy_path(mock_anthropic_client):
    from modules.llm_interface import LLMInterface
    llm = LLMInterface(provider="anthropic")
    result = llm._call_anthropic("user", "system")
    assert "cards" in result
    mock_anthropic_client.messages.create.assert_called_once()

def test_anthropic_retries_then_succeeds(mock_anthropic_client):
    mock_anthropic_client.messages.create.side_effect = [
        anthropic.RateLimitError(
            message="rate limit",
            response=MagicMock(status_code=429),
            body=None,
        ),
        MagicMock(content=[MagicMock(text='{"cards": []}')]),
    ]
    from modules.llm_interface import LLMInterface
    llm = LLMInterface(provider="anthropic")
    result = llm._call_anthropic("u", "s")
    assert mock_anthropic_client.messages.create.call_count == 2

def test_anthropic_unbounded_recursion_post_M2(mock_anthropic_client):
    """After M2: 5 attempts, then RateLimitError propagates."""
    mock_anthropic_client.messages.create.side_effect = anthropic.RateLimitError(
        message="rate limit",
        response=MagicMock(status_code=429),
        body=None,
    )
    from modules.llm_interface import LLMInterface
    llm = LLMInterface(provider="anthropic")
    import pytest
    with pytest.raises(anthropic.RateLimitError):
        llm._call_anthropic("u", "s")
    assert mock_anthropic_client.messages.create.call_count == 5
```

Three tests, three branches: happy, retry-recovery, give-up. M5's M2-related acceptance criterion ("at least one test for each `_call_*` method that exercises rate-limit-then-success") is satisfied by tests like the second one.

### Skipping a step

- Skip `mock_anthropic_client` and call the real Anthropic API: tests are slow, flaky, cost money, fail offline. M5's acceptance criterion explicitly says "no real network calls."
- Skip `db_session` scope=function: tests pollute each other. A test that creates a session ID 1 fails when the next test expects ID 1 to be free.
- Skip `app.dependency_overrides.clear()`: the override leaks across tests, and the test that runs after yours sees your fake DB. Fixture teardown is not optional.
- Skip `autouse=True` on `no_real_sleep`: every retry test sleeps for real, your suite takes 5 minutes instead of 5 seconds.

---

## Concept 8: parametrize for testing both providers

```python
import pytest

@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_initializes(provider, mock_anthropic_client, mock_openai_client):
    from modules.llm_interface import LLMInterface
    llm = LLMInterface(provider=provider)
    assert llm.provider == provider
```

Pytest runs the test twice, once per provider value. The fixture parameters that aren't relevant to a particular run are still requested but harmless.

For test data:

```python
@pytest.mark.parametrize("status,expected_count", [
    ("approved", 5),
    ("rejected", 3),
    ("pending", 2),
])
def test_count_by_status(db_session, status, expected_count):
    # ... seed cards, call function, assert
```

Three tests from one function body. Coverage scales linearly with parametrize entries, not lines of code.

---

## Common Mistakes

- **Using `scope="session"` for the DB fixture.** All tests share one DB; order matters; flakiness ensues.
- **Putting fixtures only in test files instead of `conftest.py`.** Other tests that need them break with `fixture not found`.
- **Patching the wrong import path.** `monkeypatch.setattr("anthropic.Anthropic", ...)` patches the original module, but `modules/llm_interface.py` already did `from anthropic import Anthropic` and bound the name into its own namespace. You must patch `modules.llm_interface.Anthropic` instead. Rule: patch where the name is **used**, not where it's defined.
- **Forgetting to mock `time.sleep`.** Tests that exercise retry paths sleep for the full backoff. Test runs go from 5s to 5min.
- **Returning `MagicMock()` from `_get_db` instead of yielding a session.** FastAPI does `Depends(get_db)` which calls `next(get_db())`. If `get_db` doesn't yield a real session, `db.query(...)` returns another MagicMock, and your test passes for the wrong reason.
- **Asserting `mock.called` instead of `mock.assert_called_once()`.** `.called` is a `MagicMock` attribute that's *also* a MagicMock — always truthy. Use the explicit assertion methods.

---

## References

- pytest fixtures: https://docs.pytest.org/en/stable/explanation/fixtures.html
- pytest monkeypatch: https://docs.pytest.org/en/stable/how-to/monkeypatch.html
- FastAPI testing: https://fastapi.tiangolo.com/tutorial/testing/
- FastAPI dependency overrides: https://fastapi.tiangolo.com/advanced/testing-dependencies/
- unittest.mock: https://docs.python.org/3/library/unittest.mock.html
- pytest-cov: https://pytest-cov.readthedocs.io/

Source files this doc anticipates exercising:

- `modules/llm_interface.py` (every `_call_*` method)
- `backend/services/session_service.py` (the orchestration paths)
- `backend/api/v1/sessions.py` and friends (route handlers via TestClient)
