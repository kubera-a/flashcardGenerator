# Best Practice 02 — Typed Exceptions Over String-Matched Errors

**Catch the exception class, not a substring of its message.** Every modern SDK exports a hierarchy of typed exceptions exactly so you don't have to do `if "rate limit" in str(e).lower()`.

---

## Why this matters in flashcardGenerator

`modules/llm_interface.py` has four call sites with the same anti-pattern:

```python
# llm_interface.py:79-85 (and lines 111, 293, 512)
except Exception as e:
    logger.error(f"Error calling OpenAI API: {e}")
    if "rate limit" in str(e).lower():
        logger.info("Rate limit hit, backing off and retrying...")
        time.sleep(5)
        return self._call_openai(prompt, system_prompt, **kwargs)
    raise
```

Concept doc 03 already explored why the recursion is broken. This best-practice doc focuses on **the error-detection contract**: `str(e).lower()` containing `"rate limit"` is how the code decides whether to retry.

Three things wrong with that contract:

1. **SDK message text drifts between versions.** `anthropic` 0.18 said "Rate limit exceeded"; 0.40 might say "Rate limited"; 0.55 might say "Quota exhausted." If "rate limit" stops appearing, retries silently stop happening.
2. **Other 429-shaped errors miss.** Anthropic raises `OverloadedError` for server-side capacity issues — fundamentally retry-worthy, but no "rate limit" substring.
3. **False positives.** A user prompt or document containing "Note: rate-limited" can echo back in an error message; we retry an unretryable error.

The fix is to catch the typed exception classes the SDKs export.

---

## The anti-pattern

```python
try:
    response = self.client.messages.create(...)
except Exception as e:
    if "rate limit" in str(e).lower():
        time.sleep(5)
        return self._call_anthropic(...)  # recursive retry
    elif "timeout" in str(e).lower():
        # different handling
        raise TimeoutError("LLM timed out")
    elif "authentication" in str(e).lower():
        raise PermissionError("Bad API key")
    else:
        raise
```

Why it's bad:

1. **Coupling to message text.** SDK release notes don't promise message stability. Locale changes, API version changes, even trivial wording tweaks break your handler silently.
2. **Bare `except Exception`.** `KeyboardInterrupt` doesn't inherit from `Exception` (good — `Ctrl+C` still works) but pretty much everything else does. You're catching `KeyError`, `AttributeError`, programming errors that should be visible.
3. **Logic by string parsing.** You can't tell at-a-glance which conditions are handled. With typed exceptions, the IDE shows you autocomplete on the SDK module.
4. **Loss of original context.** When you wrap it in `TimeoutError`, the original stack trace is gone unless you `raise TimeoutError(...) from e`.

---

## The recommended pattern

Catch the exact exception types the SDK exports.

```python
import anthropic
import openai

try:
    response = self.client.messages.create(...)
except anthropic.RateLimitError:
    # bounded retry, see best-practice 03
    raise  # let tenacity decorator handle it
except anthropic.APITimeoutError:
    logger.warning("Anthropic timed out")
    raise
except anthropic.AuthenticationError:
    logger.error("Bad ANTHROPIC_API_KEY")
    raise
except anthropic.APIStatusError as e:
    if e.status_code == 429:
        raise  # not strictly RateLimitError but acts like one
    if e.status_code >= 500:
        raise  # server-side, retry
    raise  # 4xx other than 429 — don't retry
```

Each except is specific. Each handler reads as English: "if the SDK says rate limit, do X; if it says auth, do Y."

### What the SDK actually exports

For `anthropic` (typical hierarchy):

```
anthropic.APIError                      # base for all SDK errors
├── anthropic.APIConnectionError        # network failed
│   └── anthropic.APITimeoutError       # specifically a timeout
├── anthropic.APIStatusError            # got a response, but error status
│   ├── anthropic.BadRequestError       # 400
│   ├── anthropic.AuthenticationError   # 401
│   ├── anthropic.PermissionDeniedError # 403
│   ├── anthropic.NotFoundError         # 404
│   ├── anthropic.ConflictError         # 409
│   ├── anthropic.UnprocessableEntityError # 422
│   ├── anthropic.RateLimitError        # 429
│   └── anthropic.InternalServerError   # 5xx
```

OpenAI exports a similar hierarchy under `openai.RateLimitError`, `openai.APIConnectionError`, `openai.AuthenticationError`, etc.

These are the public contract. The SDK maintainers commit to them; the messages they format inside, they don't.

### Combine with `retry` decorator

The cleanest version uses `tenacity` (see best-practice 03 and concept doc 05):

```python
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

@retry(
    retry=retry_if_exception_type((
        anthropic.RateLimitError,
        anthropic.APIConnectionError,
        anthropic.InternalServerError,
        openai.RateLimitError,
        openai.APIConnectionError,
        openai.InternalServerError,
    )),
    wait=wait_exponential_jitter(initial=1, max=60),
    stop=stop_after_attempt(5),
    reraise=True,
)
def _call_llm(self):
    return self.client.messages.create(...)
```

Now the function body has no try/except at all. It's just the call. The decorator handles retries on the named typed exceptions.

### Defining your own exception types at module boundaries

Sometimes you need to translate an SDK exception into something your callers should see. The pattern:

```python
# modules/llm_interface.py
class LLMError(Exception):
    """Raised by LLMInterface for LLM-related failures."""

class LLMRateLimitError(LLMError):
    """Provider rate limit exceeded after retries."""

class LLMAuthError(LLMError):
    """Provider rejected our API key."""

# usage:
try:
    return self._call_anthropic(...)
except anthropic.RateLimitError as e:
    raise LLMRateLimitError(f"Anthropic rate limited after retries") from e
except anthropic.AuthenticationError as e:
    raise LLMAuthError("Bad ANTHROPIC_API_KEY") from e
```

The `from e` preserves the cause chain — `traceback.format_exc()` shows both. Without `from e`, the original exception is lost in `sys.last_traceback` only.

This module-level wrapper:
- Lets callers depend on `LLMError` / `LLMRateLimitError` instead of `anthropic.RateLimitError` directly.
- Makes the abstraction provider-agnostic — the same type is raised whether OpenAI or Anthropic was the underlying provider.
- Mirrors the pattern used by `modules/anki_connect.py:20`:
  ```python
  class AnkiConnectError(Exception):
      """Raised when AnkiConnect is unreachable or returns an error."""
  ```
  which similarly wraps `httpx.ConnectError`, `httpx.TimeoutException`, `httpx.HTTPStatusError`.

---

## What it looks like in this codebase post-M2

Before:

```python
def _call_anthropic(self, prompt, system_prompt, **kwargs):
    params = {**self.config, **kwargs}
    try:
        response = self.client.messages.create(...)
        return response.content[0].text
    except Exception as e:
        logger.error(f"Error calling Anthropic API: {e}")
        if "rate limit" in str(e).lower():
            time.sleep(5)
            return self._call_anthropic(prompt, system_prompt, **kwargs)
        raise
```

After:

```python
@_RETRY_LLM
def _call_anthropic(self, prompt, system_prompt, **kwargs):
    params = {**self.config, **kwargs}
    response = self.client.messages.create(...)
    return response.content[0].text
```

The retry decorator (defined once at module top) catches `anthropic.RateLimitError` and `openai.RateLimitError` by type. No string matching anywhere.

---

## Putting it together: a request that fails three times

User uploads a PDF. Anthropic is having a bad day.

**Old behavior:**

1. `_call_anthropic_with_pdf` → 429 from Anthropic.
2. `except Exception`: `"rate limit"` matched → recurse, time.sleep(5), call self.
3. → 429 again, recurse, sleep, call self.
4. ... 100 frames deep ...
5. Eventually `RecursionError` or memory exhaustion or process death.
6. The outer `except` in `process_pdf_and_generate_cards` catches → marks session FAILED.
7. Logs: "Rate limit hit, backing off and retrying..." × 100. Real cause buried.

**New behavior with typed exceptions + tenacity:**

1. `_call_anthropic_with_pdf` (decorated) → 429.
2. tenacity sees `anthropic.RateLimitError` in `retry_if_exception_type` list.
3. Sleep 1s + jitter. Retry.
4. → 429. Sleep 2s. Retry.
5. → 429. Sleep 4s. Retry.
6. → 429. Sleep 8s. Retry.
7. → 429. tenacity: `stop_after_attempt(5)` reached → reraise the last exception.
8. The outer `except anthropic.RateLimitError` (or generic `except` with `from`) wraps in `LLMRateLimitError`.
9. `process_pdf_and_generate_cards` catches → marks session FAILED with a helpful message.
10. Logs: 4 "Retrying ... in N seconds as it raised RateLimitError" lines + 1 final error. Total elapsed: ~30s.

Skip step 8 (don't wrap in module-specific exception) and the FastAPI route still sees `anthropic.RateLimitError`, which is leaky abstraction. Skip step 6 (catch `Exception` instead of typed) and you back to the original mess.

---

## Common Mistakes

- **`except Exception:` followed by `if "X" in str(e):`.** This is the anti-pattern in flagship form.
- **Catching `Exception` in the route handler "to give a clean error response."** FastAPI's exception-handler middleware does this for you; the route should let typed exceptions bubble.
- **Catching the wrong type because of a fluent API.** `openai.OpenAI()` returns a client; `client.chat.completions.create()` raises `openai.RateLimitError` (not a generic `Exception`). Read the SDK's `_exceptions.py` module to know what's exported.
- **`raise X("...")` without `from e`.** Loses the cause chain. Always `raise X("...") from e` when wrapping.
- **Translating every SDK error into a custom one.** You don't have to wrap `AuthenticationError` if the caller doesn't need to handle it specially. Wrap when the wrapping adds value (e.g., abstracting away which provider failed).
- **Using `BaseException` instead of `Exception`.** `BaseException` includes `KeyboardInterrupt` and `SystemExit`. Catching it makes Ctrl+C not work. Always `Exception` (or more specific).

---

## References

- Python exceptions hierarchy: https://docs.python.org/3/library/exceptions.html
- Anthropic SDK errors: https://github.com/anthropics/anthropic-sdk-python (see `_exceptions.py`)
- OpenAI SDK errors: https://github.com/openai/openai-python (see `_exceptions.py`)
- The "Errors are Values" essay (Go-flavored but universal): https://go.dev/blog/errors-are-values

This codebase's relevant files:

- `modules/llm_interface.py:79-117, 293-301, 512-520` (the four anti-pattern blocks)
- `modules/anki_connect.py:20-23` (the pattern done right — typed `AnkiConnectError`)
