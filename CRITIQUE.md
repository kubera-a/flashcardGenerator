# Critique: M5 — Backend Test Coverage (Second Pass)

Second-pass multi-lens code review of the M5 changes after Cycle 1's `/critique-fix` (commit `cad3ea5`). Same scope: all changes from `cf73a8e..HEAD`.

This pass focuses on:
1. **Issues introduced by Cycle 1 fixes** (cosmetic regressions, broken docstring examples, leftover stylistic drift from automated migration)
2. **Issues the first pass missed** (subtle coverage holes, mock-fidelity drift not caught earlier, brittle cleanup)

The bar for findings here is higher than Cycle 1: Cycle 1 caught the obvious false-passing tests and structural duplication. The remaining issues are nuanced — most are LOW-severity. There are also some HIGH-severity ones (a docstring example that won't work, a mock-fidelity slip).

---

## Findings

### 1. Docstring opt-out example in `no_real_sleep` is broken — would raise KeyError

**Severity:** HIGH (introduced by Cycle 1)
**Category:** Test design / Documentation
**Reviewer:** (a) Test design, (b) Production correctness
**File:** `tests/conftest.py:170-173`

**What the docstring says:**
```python
"""
To opt out, override `time.sleep` back to the real
function inside the test:

    import time as _time
    monkeypatch.setattr("time.sleep", _time.__class__.__dict__["sleep"])
"""
```

This code is wrong. `_time.__class__` is `<class 'module'>`, and `module.__dict__` does NOT contain `sleep` — `sleep` is an attribute of the `time` module *instance*, not its class. Running this code raises `KeyError: 'sleep'`. Anyone who follows the docstring's instructions hits a confusing error.

Verified directly:
```
>>> import time as _time
>>> _time.__class__.__dict__["sleep"]
KeyError: 'sleep'
```

**Why it matters:**
A docstring that ships with provably-broken code is worse than no docstring — it costs the next person who needs the opt-out two unnecessary debug cycles. Cycle 1 added this guidance; Cycle 2 should fix it before any test ever needs it.

**The fix:**
The correct way to capture the original `time.sleep` before the autouse override patches it is to grab a reference at module import time, before any fixtures run, and use that reference to opt out:

```python
# At top of conftest.py, captured once:
import time as _time

_REAL_SLEEP = _time.sleep

# Then in the docstring, point to the captured reference:
"""
To opt out:
    monkeypatch.setattr("time.sleep", _REAL_SLEEP)
"""
```

But there's no consumer of this guidance yet, so the simpler fix is to **delete the broken example entirely** and just say "to opt out, restore `time.sleep` to the real function before invoking code that needs to sleep — see pytest's monkeypatch docs."

---

### 2. Cycle-1 migration introduced ugly multi-line signature artefacts

**Severity:** LOW (introduced by Cycle 1)
**Category:** Maintainability
**Reviewer:** (c) Maintainability
**Files:**
- `tests/services/test_prompt_evolution_service.py:177-179, 222-224`
- `tests/api/test_cards.py:173-175`

**What the code looks like:**
```python
def test_approve_suggestion_creates_new_active_version_and_deactivates_old(
    db_session, seed_active_prompt
, make_session):
    s = make_session(prompt_version_id=seed_active_prompt.id)
```

The Cycle-1 sed-style migration that added `make_session` / `make_card` to fixture arg lists handled multi-line def signatures by literally appending `, make_session` after the closing line's last arg — producing the awkward `\n, make_session)` formatting seen on lines 178-179 of `test_prompt_evolution_service.py` (and similar in 223-224, and in `test_cards.py:173-175`).

This is valid Python and ruff-format would normalise it, but it's visibly different from the surrounding style. Anyone reading these tests will notice.

**Why it matters:**
A code-style nit, but propagates the impression that the migration was rushed. Future readers may assume the file's style is intentional and follow the broken pattern.

**The fix:**
Run `ruff format tests/` (the project already uses ruff, per `pyproject.toml:96-107`) to normalise these signatures. Or hand-fix the three known sites — they're each two lines.

```python
def test_approve_suggestion_creates_new_active_version_and_deactivates_old(
    db_session, seed_active_prompt, make_session
):
```

---

### 3. `description` parameter on the parametrized retry test is unused — dead arg, confusing reader

**Severity:** LOW (introduced by Cycle 1)
**Category:** Maintainability
**Reviewer:** (c) Maintainability, (a) Test design
**File:** `tests/test_llm_interface.py:259-299`

**What the code does:**
```python
@pytest.mark.parametrize(
    "make_exc, expected_calls, description",
    [
        (lambda: anthropic.RateLimitError(...), 5, "rate_limit_retries_5x"),
        (lambda: anthropic.APIConnectionError(...), 5, "connection_retries_5x"),
        (lambda: anthropic.AuthenticationError(...), 1, "auth_does_not_retry"),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_anthropic_retry_policy_per_exception_type(
    mock_anthropic_client, make_exc, expected_calls, description
):
    """The retry policy is a typed allowlist with stop_after_attempt(5)."""
    exc = make_exc()
    ...
```

`description` is captured in the test signature but never referenced in the body. The intent appears to have been: use it as test IDs via the `ids=lambda v: v if isinstance(v, str) else ""` callback. But `parametrize.ids` of that form runs against EACH value across all parameters (not just `description`), and returns `""` for the lambdas and ints, leaving only the description strings — pytest then concatenates them per case. This works, but it's a roundabout way to express what `pytest.param(..., id="rate_limit_retries_5x")` does directly.

**Why it matters:**
- The `description` parameter is dead code — flagged as unused by ruff/pylint configurations.
- The `ids=` lambda is harder to read than `pytest.param(..., id="...")`.
- A future maintainer who tries to remove the unused arg will break the `ids` callback indirectly.

**The fix:**
Use `pytest.param` with explicit `id`:

```python
@pytest.mark.parametrize(
    "make_exc, expected_calls",
    [
        pytest.param(
            lambda: anthropic.RateLimitError(message="...", response=MagicMock(status_code=429), body=None),
            5,
            id="rate_limit_retries_5x",
        ),
        pytest.param(
            lambda: anthropic.APIConnectionError(request=MagicMock()),
            5,
            id="connection_retries_5x",
        ),
        pytest.param(
            lambda: anthropic.AuthenticationError(message="...", response=MagicMock(status_code=401), body=None),
            1,
            id="auth_does_not_retry",
        ),
    ],
)
def test_anthropic_retry_policy_per_exception_type(
    mock_anthropic_client, make_exc, expected_calls
):
    ...
```

This is the canonical pytest-parametrize style: drops the unused arg, makes the IDs explicit, and pyright/mypy can verify the signatures match.

---

### 4. `set_test_api_keys` tripwire eagerly imports `config.settings` and `modules.llm_interface` for EVERY test — even pure-function tests that don't need them

**Severity:** LOW (introduced by Cycle 1)
**Category:** Test design
**Reviewer:** (a) Test design
**File:** `tests/conftest.py:139-151`

**What the code does:**
```python
@pytest.fixture(autouse=True)
def set_test_api_keys(monkeypatch):
    import config.settings
    import modules.llm_interface as _llm_mod
    ...
    assert config.settings.OPENAI_API_KEY == "test-openai-key"
    assert _llm_mod.OPENAI_API_KEY == "test-openai-key"
```

The Cycle-1 tripwire assertion is correct in spirit: it verifies both name paths see the patched value. But moving the imports into the fixture body means **every** test in the suite — including the 9 pure-function tests for `_extract_json_from_response` that don't touch `LLMInterface` — pays the import cost. The original autouse fixture was lean; the tripwire bloated it.

In practice, both modules are likely imported by other tests in the same process, so the cost is paid once per session (Python caches imports). But the tripwire's fundamental purpose — "if a future refactor changes which name `LLMInterface.__init__` reads, fail loudly" — would be better served by a single contract-level test, not a tripwire on every test setup.

**Why it matters:**
- Couples every test to the LLM module's import chain. If a future refactor moves `OPENAI_API_KEY` out of `config.settings`, every test in the suite fails — including pure-function tests that have nothing to do with API keys.
- The autouse fixture's blast radius is now wider than before. Cycle-1's intent was right; the implementation adds friction.

**The fix:**
Move the tripwire from per-test autouse to a single dedicated test:

```python
# In tests/test_conftest_invariants.py (new) or tests/test_setup.py
def test_set_test_api_keys_patches_both_name_paths(set_test_api_keys):
    """Tripwire: both name paths must observe the patched value.
    If LLMInterface.__init__ is refactored to read from a different name,
    this test fails — and only this test fails, not the whole suite."""
    import config.settings
    import modules.llm_interface as _llm_mod
    assert config.settings.OPENAI_API_KEY == "test-openai-key"
    assert _llm_mod.OPENAI_API_KEY == "test-openai-key"
```

Then the autouse fixture goes back to just the `monkeypatch.setattr` calls. One test fails on regression; the rest stay focused.

---

### 5. `_make_suggestion` was NOT promoted to a fixture — Cycle 1's DRY pass was incomplete

**Severity:** LOW (missed by Cycle 1)
**Category:** Maintainability
**Reviewer:** (c) Maintainability
**File:** `tests/services/test_prompt_evolution_service.py:161-174`

**What the code does:**
The Cycle-1 critique-fix promoted `_make_session` and `_make_card` to conftest factory fixtures (`make_session`, `make_card`). But `_make_suggestion` — used 4 times in `test_prompt_evolution_service.py` — remained a local helper.

**Why it matters:**
This isn't a duplication problem (only one test file uses `_make_suggestion`), but it's an inconsistency: the same migration logic was applied to two helpers and skipped on a third. A reader looking at the file and noticing `make_session` came from conftest will assume `_make_suggestion` does too — and waste time chasing it.

**The fix:**
Either promote `_make_suggestion` to conftest as `make_suggestion` (consistent with the other two), OR add a comment noting why it stayed local (e.g., "single-file usage; promote if a second test file needs it").

The cheaper fix is the comment:
```python
# Single-file helper — kept local because only this file builds
# PromptSuggestion rows. If another test file needs it, promote to
# conftest as `make_suggestion` (mirrors `make_session`/`make_card`).
def _make_suggestion(db, prompt_version_id, session_id):
    ...
```

---

### 6. `_seed_session` / `_seed_card` wrappers (Cycle-1 pattern in test_sessions.py and test_export.py) re-introduce the duplication the factory was supposed to remove

**Severity:** LOW (introduced by Cycle 1)
**Category:** Maintainability
**Reviewer:** (c) Maintainability
**Files:**
- `tests/api/test_sessions.py:30-43` (`_SESSIONS_DEFAULTS` + `_seed_session`)
- `tests/api/test_export.py:40-58` (`_seed_session` + `_seed_card`)

**What the code does:**
Cycle 1 promoted `make_session` to a conftest factory. But `test_sessions.py` and `test_export.py` had file-specific defaults (`lecture.pdf`, `anthropic`, `READY` status, etc.) that didn't match the conftest factory's defaults (`test.pdf`, `openai`, no status). To preserve backward compatibility, Cycle 1 introduced thin wrappers:

```python
# test_sessions.py
def _seed_session(make_session, **overrides):
    args = {**_SESSIONS_DEFAULTS, **overrides}
    return make_session(**args)

# test_export.py
def _seed_session(make_session, filename="lecture.pdf", display_name=None):
    return make_session(
        filename=filename,
        file_path=f"/tmp/{filename}",
        llm_provider="anthropic",
        display_name=display_name,
    )
```

The duplication moved one level up: now there are TWO `_seed_session` wrappers (with different signatures and defaults!), each re-implementing "build a session with this file's defaults." A reader has to know which file they're in to understand the wrapper's behaviour.

**Why it matters:**
Cycle 1's promotion was supposed to centralise session-building. The wrappers re-fragment it. If a third API test file is added and needs its own defaults, will it get its own `_seed_session` too? The pattern doesn't scale cleanly.

**The fix:**
Two options:
- **(a) Drop the wrappers.** Each call site passes the overrides explicitly. More verbose at the call site, but no hidden defaults: `s = make_session(filename="lecture.pdf", llm_provider="anthropic", status=SessionStatus.READY.value, total_chunks=5)`.
- **(b) Provide named factories per use-case.** Add `make_export_session` and `make_processing_session` to conftest, each calling `make_session` with the right preset. Tests then use the factory whose name matches their intent.

Option (b) is cleaner if more API test files are coming; option (a) is cleaner if this is the steady state. Cycle 2 should pick one and document it. Currently the wrappers are an unstable middle ground.

---

### 7. The `description` arg in parametrize signature was supposed to ALSO appear in test IDs — it doesn't, due to lambda

**Severity:** LOW (introduced by Cycle 1)
**Category:** Test design / pytest idiom
**Reviewer:** (a) Test design
**File:** `tests/test_llm_interface.py:285-287`

**What the code does:**
```python
ids=lambda v: v if isinstance(v, str) else "",
```

The intent: use the `description` string as the test ID. But `pytest.parametrize`'s `ids` callable runs against EVERY parameter value (the lambda for `make_exc`, the int for `expected_calls`, AND the string for `description`). The lambda returns `""` for the non-string params and the description for the string one — pytest then concatenates them. The result IS what the author wanted, by coincidence.

But the test ID only works because nothing else in the parametrize is a string. If `expected_calls` were ever changed to a string (e.g., "5x"), this would break silently.

**Why it matters:**
Subtle. The test IDs render correctly today but the rendering logic is fragile to a parametrize-shape change.

**The fix:**
Same as Finding #3: switch to `pytest.param(..., id="...")`. Then the ID is explicit, doesn't depend on type inspection, and the unused `description` parameter goes away.

---

### 8. `test_auto_correct_wraps_db_commit_failure` does not actually verify the test scenario — `db_session.commit` patch is overridden by `auto_correct_card` itself

**Severity:** MEDIUM (missed by Cycle 1, introduced by Cycle 1)
**Category:** Production correctness
**Reviewer:** (b) Production correctness
**File:** `tests/services/test_card_service.py:209-247`

**What the code does:**
```python
def _broken_commit():
    raise RuntimeError("DB constraint violation")

monkeypatch.setattr(db_session, "commit", _broken_commit)

with pytest.raises(ValueError, match="Failed to auto-correct"):
    card_service.auto_correct_card(db_session, c.id)
```

This test does pass. But trace what happens: `auto_correct_card` calls `db.commit()` inside the try-block. The patched `_broken_commit` raises `RuntimeError`. The `except Exception as e: raise ValueError(...)` catches it. So the test confirms: a commit raising `RuntimeError` becomes a wrapped `ValueError`.

**However**, the docstring claims "any failure inside the try-block surfaces as a ValueError." But the test only proves it for `RuntimeError`. What about `IntegrityError` (the realistic DB failure mode the test name suggests)? `RuntimeError` is fine for proving "an arbitrary exception inside the try is caught," but not for "a DB integrity violation surfaces as 400." The test name is more ambitious than the test body.

**Why it matters:**
The test passes today and pins the wrap-everything contract for any `Exception`. But the realistic failure mode (`sqlalchemy.exc.IntegrityError`) isn't exercised. If someone later narrows the except clause to `(RuntimeError, ValueError)` thinking that catches "the realistic cases," the IntegrityError path silently propagates as a 500 — and this test still passes because it uses `RuntimeError`.

**The fix:**
Use a real SQLAlchemy exception type:

```python
from sqlalchemy.exc import IntegrityError

def _broken_commit():
    raise IntegrityError("UNIQUE constraint failed", None, None)

monkeypatch.setattr(db_session, "commit", _broken_commit)
with pytest.raises(ValueError, match="Failed to auto-correct"):
    card_service.auto_correct_card(db_session, c.id)
```

This pins the realistic failure mode, not just any-Exception-becomes-ValueError.

---

### 9. `mock_openai_client` fixture's default response shape is silently OK because `response.choices[0].message.content` is a string (not a list-of-blocks like Anthropic) — but is the per-call mock idiomatic?

**Severity:** LOW (missed by Cycle 1)
**Category:** Test design / mock fidelity
**Reviewer:** (a) Test design
**File:** `tests/conftest.py:204-224`

**What the code does:**
```python
fake_client.chat.completions.create.return_value = MagicMock(
    choices=[
        MagicMock(
            message=MagicMock(content='{"cards": [{"front": "Q?", "back": "A."}]}')
        )
    ]
)
```

OpenAI's response object's `choices[0].message.content` is a string. The mock provides exactly that. So unlike the Anthropic mock (which had the typed-block issue, Cycle-1 Finding #3), the OpenAI mock is structurally correct.

**However**, modern OpenAI SDK responses can return:
- `choices[0].message.content` (string) for normal completions.
- `choices[0].message.tool_calls` for tool-use responses.
- `choices[0].message.refusal` for safety-refusal responses.

The mock doesn't cover the latter two. A future production code path that asks "did the model refuse?" would have no test fixture to drive it.

**Why it matters:**
This isn't false-passing — production code today only reads `.content`, so the mock matches. But it limits test ergonomics for future work. As OpenAI adds new fields, the mock will need updating. Worth flagging now so a future reviewer doesn't reproduce the Anthropic non-text-block surprise.

**The fix:**
Optional. Add a comment to the fixture noting the OpenAI mock's known limits:

```python
@pytest.fixture
def mock_openai_client(monkeypatch):
    """Replace ... Note: this fixture only covers `choices[0].message.content`
    (the string-completion path). Tool-call and refusal responses
    (`message.tool_calls`, `message.refusal`) are NOT shaped — tests that
    exercise those paths must construct their own MagicMock with the
    appropriate attributes, mirroring `test_call_anthropic_raises_attribute_error_on_non_text_first_block`
    in test_llm_interface.py."""
    ...
```

This is purely documentation; no code change.

---

### 10. The xfail strict=False decision was kept (Cycle-1 Finding #9 was deferred) — but the reason string is now stale relative to the M5 test-pass

**Severity:** LOW (missed by Cycle 1)
**Category:** Maintainability
**Reviewer:** (c) Maintainability
**File:** `tests/test_modules.py:47-58`

**What the docstring says:**
```python
@pytest.mark.xfail(
    strict=False,
    reason=(
        "Pre-existing failure (predates M5). `clean_text` does ..."
        "Marked xfail in M5 (test-coverage milestone) — fix belongs in a "
        "separate `clean_text` correctness ticket; rewriting it here would "
        "expand M5's scope and risk regressions in callers that depend on "
        "the current single-line behaviour."
    ),
)
```

The reason mentions "in M5" as if M5 is in progress. M5 is now committed (`004f751`). If/when this xfail is fixed, the new ticket reference should be the actionable signal — not "M5's scope." A maintainer reading the trace today gets a snapshot of M5's reasoning frozen in the past.

**Why it matters:**
Reason strings are documentation. As soon as the milestone they reference is closed, they become stale. The fix is one of two things: (1) parameterize the reason to point to a tracked issue/ROADMAP item, or (2) rewrite past-tense.

**The fix:**
Either:
```python
reason="Pre-existing failure: clean_text's join-then-split collapses 'This is a header' onto the main content line. Fix tracked as ROADMAP item TODO; xfailed because rewriting clean_text outside its dedicated ticket risks unexpected caller regressions."
```
Or, if there's no ROADMAP item yet, leave a comment to add one:
```python
# TODO: file ROADMAP item for clean_text correctness, then update the xfail reason below to reference it.
```

---

### 11. Cycle-1 didn't add any tests for `mock_anthropic_client` mock-fidelity around `tool_use` blocks — only the empty `spec=[]` block 0 case

**Severity:** LOW (missed by Cycle 1)
**Category:** Coverage gaps / mock fidelity
**Reviewer:** (d) Coverage gaps
**File:** `tests/test_llm_interface.py:305-326`

**What the code does:**
The Cycle-1-added test:
```python
block_zero = MagicMock(spec=[])  # no `text` attr at all
```

Uses `spec=[]` to disable arbitrary attribute access. This pins one failure mode: "block has no text attribute." But Anthropic's tool-use response blocks have `.type == "tool_use"` and `.input` / `.name` — production code that reads `.text` on such a block would also fail, just with a different error.

**Why it matters:**
Cycle 1's fix pinned the simplest case. The realistic case is a `tool_use` block with structured fields. Cycle 2 could expand to cover that, OR document that the spec=[] case is sufficient as a single-witness lock-in.

**The fix:**
Optional expansion. Either accept `spec=[]` as the canonical witness (and add a note explaining why), OR add a more realistic block with the actual Anthropic tool-use shape:

```python
def test_call_anthropic_handles_tool_use_block(mock_anthropic_client):
    """A tool_use content block (production path for tool-using prompts)
    has `.type == 'tool_use'` and `.input` / `.name` but no `.text`.
    Production reads `content[0].text` and fails — same failure surface
    as the spec=[] block-zero test, just with a more realistic shape."""
    tool_block = MagicMock()
    tool_block.type = "tool_use"
    tool_block.name = "some_tool"
    tool_block.input = {"arg": "val"}
    # Crucially: no .text attribute — set spec to disable it
    del tool_block.text  # actually this won't work on MagicMock; spec=["type","name","input"] would
    ...
```

Or just leave a note that the `spec=[]` case is sufficient.

---

### 12. `tests/conftest.py:102-108` — `_get_db_override`'s `try/finally: pass` is dead code

**Severity:** LOW (missed by Cycle 1)
**Category:** Code quality / Maintainability
**Reviewer:** (c) Maintainability
**File:** `tests/conftest.py:102-108`

**What the code does:**
```python
def _get_db_override():
    try:
        yield db_session
    finally:
        pass  # cleanup happens in db_session's teardown
```

The `try/finally` with `pass` body is dead — it does nothing. The comment explains the intent (cleanup is elsewhere) but the syntax is misleading: a reader expects `finally` to do something. If cleanup truly happens in `db_session`'s teardown, just yield without try/finally:

```python
def _get_db_override():
    yield db_session
```

The simplification removes the visual cue that "something happens here." If a reviewer ever wondered whether the `pass` was a TODO, they'd waste time confirming it isn't.

**Why it matters:**
Pure code hygiene. Pre-dates Cycle 1 — caught here because Cycle 1 reformatted nearby code without simplifying this.

**The fix:**
Drop the try/finally:

```python
def _get_db_override():
    """Yield the test session for the duration of the request."""
    yield db_session
```

---

### 13. `seed_active_prompt` fixture creates a prompt with `is_active=True` — silently constrains other tests' setup

**Severity:** LOW (missed by Cycle 1)
**Category:** Test design / fixture independence
**Reviewer:** (a) Test design
**File:** `tests/conftest.py:276-295`

**What the fixture does:**
```python
@pytest.fixture
def seed_active_prompt(db_session):
    pv = PromptVersion(
        prompt_type=PromptType.GENERATION.value,
        ...
        is_active=True,
    )
```

The fixture name promises an "active" prompt and the implementation delivers — but tests that combine `seed_active_prompt` with their own custom `PromptVersion` insertions can produce inconsistent state (multiple "active" generation prompts at once, which production likely never permits via DB constraints or service-layer invariants).

`test_get_active_prompt_returns_active_row` (in `test_prompt_service.py`) exercises this exact path: it relies on the fixture for the active row, and the service's "first match" query returns the fixture's prompt. If the fixture later inserts more rows, the test could pass against the wrong row.

**Why it matters:**
Subtle test-ordering-or-data dependency. Today the fixture is benign (one row, one query, one match). If a future test layers additional active prompts on top, the assumption "fixture gives us THE active prompt" breaks silently.

**The fix:**
Either (a) document the contract more strongly:

```python
"""Insert a row into `prompt_versions` so services depending on an active
generation prompt have something to find. Use exactly once per test —
do NOT insert additional `is_active=True` rows of the same prompt_type
without first deactivating this fixture's row."""
```

Or (b) make it a generator that auto-cleans up:
```python
@pytest.fixture
def seed_active_prompt(db_session):
    pv = PromptVersion(...)
    db_session.add(pv)
    db_session.commit()
    yield pv
    # Optional: ensure no test left active prompts in conflict
```

Option (a) is the smaller change and matches the rest of the suite's fixture style.

---

## REVIEW-m5-tests.md §13 status update

The original 5 implementer judgement calls are now resolved:

| # | Judgment call | Cycle 1 status | Cycle 2 status |
|---|---|---|---|
| 1 | `set_test_api_keys` double-patch | Tripwire added | **New finding #4:** tripwire bloats every test's setup |
| 2 | `extract_chapters` stub vs real | Real bookmarked-PDF tests added | Resolved |
| 3 | 40.6%/36.9% sessions/export numbers | README note added | Resolved |
| 4 | `StaticPool` reasoning | Verified | Resolved |
| 5 | xfail strict=False | Kept (defensible) | **New finding #10:** reason string stale |

---

## Summary

| # | Finding | Severity | Origin | File |
|---|---|---|---|---|
| 1 | Broken docstring opt-out example in `no_real_sleep` | HIGH | Cycle-1 introduced | `tests/conftest.py:170-173` |
| 2 | Multi-line signature artefacts from sed migration | LOW | Cycle-1 introduced | 3 files |
| 3 | Unused `description` parameter in parametrize | LOW | Cycle-1 introduced | `tests/test_llm_interface.py:259` |
| 4 | Tripwire imports bloat every test's autouse setup | LOW | Cycle-1 introduced | `tests/conftest.py:139` |
| 5 | `_make_suggestion` not promoted (DRY pass incomplete) | LOW | Cycle-1 missed | `tests/services/test_prompt_evolution_service.py:161` |
| 6 | `_seed_session` wrappers re-fragment the duplication | LOW | Cycle-1 introduced | 2 API test files |
| 7 | `parametrize.ids` lambda fragile to parameter type | LOW | Cycle-1 introduced | `tests/test_llm_interface.py:286` |
| 8 | `test_auto_correct_wraps_db_commit_failure` uses generic RuntimeError, not realistic IntegrityError | MEDIUM | Cycle-1 introduced | `tests/services/test_card_service.py:241` |
| 9 | `mock_openai_client` doesn't model tool_calls/refusal paths | LOW | Pre-existing, missed by Cycle-1 | `tests/conftest.py:204` |
| 10 | xfail reason string references in-progress milestone | LOW | Pre-existing, missed by Cycle-1 | `tests/test_modules.py:48` |
| 11 | Tool-use Anthropic block test could be more realistic | LOW | Pre-existing, missed by Cycle-1 | `tests/test_llm_interface.py:305` |
| 12 | `_get_db_override`'s try/finally:pass is dead | LOW | Pre-existing, missed by Cycle-1 | `tests/conftest.py:104` |
| 13 | `seed_active_prompt` doesn't enforce single-active invariant | LOW | Pre-existing, missed by Cycle-1 | `tests/conftest.py:276` |

**Cycle 2 vs Cycle 1:** Cycle 1 had 16 findings; Cycle 2 has 13. The severity distribution is more concentrated at LOW: only **1 HIGH** (the broken docstring example) and **1 MEDIUM** (the IntegrityError-vs-RuntimeError mismatch in the new DB-failure test). Cycle 1 was the structural pass; Cycle 2 is mostly polish.

**The most important Cycle-2 fix:** Finding #1 (broken docstring example) — anyone who follows the documented opt-out path hits a confusing KeyError. Two-line fix.

**The second-most important:** Finding #8 — Cycle 1 added a test that pins a generic-Exception contract but uses RuntimeError as the witness, when the realistic failure mode is `sqlalchemy.exc.IntegrityError`. The test could miss a future refactor that narrows the except clause to (RuntimeError, ValueError).

**Cycle-1 introduced issues:** 7 of the 13 findings are direct results of Cycle-1's fixes — most are minor (formatting, dead args, wrapper duplication), but Finding #1 is a clean regression. The takeaway: critique-fix passes need their own light review before commit; one round of human eyes would have caught the broken docstring example.
