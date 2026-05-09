# 05 — Tenacity for Bounded Retry and Backoff

`tenacity` is a Python library that wraps a function in a retry policy via a decorator. It exists because every team eventually re-implements retry logic poorly (see concept doc 03 for what that looks like in this codebase). M2 of `ROADMAP.md` will replace the recursive retries in `modules/llm_interface.py` with either a hand-rolled bounded loop or `tenacity` — this doc gives you what you need to make that decision and write the replacement.

---

## Why this matters

`tenacity` distills the four things a retry policy needs into one decorator: **what to retry on**, **how long to wait between attempts**, **when to stop**, **what to do on each retry**. Get any of those four wrong and you produce the bug class concept doc 03 explored. `tenacity` makes the right choices easy and the wrong ones loud.

The signal you've internalized this: when you see code that catches an exception and calls `time.sleep`, you ask "is this bounded? does it jitter? does it preserve the original traceback?" — and you know `@retry` answers all three.

---

## Installation and import

```bash
uv add tenacity
```

```python
from tenacity import (
    retry,
    retry_if_exception_type,
    wait_exponential_jitter,
    stop_after_attempt,
    before_sleep_log,
)
```

That's the standard set. There are 30+ public symbols in tenacity but you almost never need more than these.

---

## Concept 1: `@retry` is the decorator

The shape:

```python
from tenacity import retry

@retry  # default policy: retry forever on any exception, no wait
def flaky():
    print("trying")
    raise ValueError("nope")

flaky()
```

Output:

```
trying
trying
trying
... (forever)
```

Default `@retry` is a footgun. **Never use bare `@retry`** — always pass parameters to bound it.

---

## Concept 2: `retry=` — what to retry on

`retry_if_exception_type(SomeException)` is the most-used predicate. It retries only when the function raises that type.

```python
import openai
from tenacity import retry, retry_if_exception_type, stop_after_attempt

@retry(
    retry=retry_if_exception_type(openai.RateLimitError),
    stop=stop_after_attempt(5),
)
def call_openai():
    response = client.chat.completions.create(...)
    return response.choices[0].message.content
```

If `call_openai` raises `RateLimitError`, retry up to 5 times. If it raises `AuthenticationError` (a different OpenAI exception), the retry is **skipped** and the original exception propagates immediately — which is what you want; bad credentials don't fix themselves.

Multiple types:

```python
import anthropic, openai

@retry(
    retry=retry_if_exception_type((
        anthropic.RateLimitError,
        anthropic.APIConnectionError,
        openai.RateLimitError,
        openai.APIConnectionError,
    )),
    stop=stop_after_attempt(5),
)
def call_llm():
    ...
```

This is the right replacement for `if "rate limit" in str(e).lower()`. The SDK's typed exceptions are the public contract; the string is not.

### Custom predicate

When the type alone isn't enough — e.g., you want to retry on `APIStatusError` only when `status_code == 429`:

```python
from tenacity import retry, retry_if_exception, stop_after_attempt

def is_retryable(exc):
    if isinstance(exc, anthropic.APIStatusError):
        return exc.status_code in {429, 503}
    return isinstance(exc, anthropic.APIConnectionError)

@retry(retry=retry_if_exception(is_retryable), stop=stop_after_attempt(5))
def call_anthropic():
    ...
```

---

## Concept 3: `wait=` — how long to wait

You want **exponential backoff with jitter**. Not constant. Not linear.

| Strategy | Wait formula | Use when |
|----------|--------------|----------|
| `wait_fixed(n)` | always n seconds | rare; e.g., polling a DB until a row appears |
| `wait_random(min, max)` | random uniform | hardly ever |
| `wait_exponential(multiplier=1, max=60)` | `min(multiplier * 2^attempt, max)` | better than fixed, but no jitter |
| `wait_exponential_jitter(initial=1, max=60)` | exponential + random jitter | **default for API retries** |

Why jitter: if 100 of your processes all hit a 429 at the same instant and all back off by exactly 8 seconds, they all retry at the same instant 8 seconds later. Jitter spreads them out.

```python
@retry(
    retry=retry_if_exception_type(openai.RateLimitError),
    wait=wait_exponential_jitter(initial=1, max=60),
    stop=stop_after_attempt(5),
)
def call_openai():
    ...
```

Wait sequence (approximate, with jitter):
- Attempt 1 fails → wait ~1s
- Attempt 2 fails → wait ~2s
- Attempt 3 fails → wait ~4s
- Attempt 4 fails → wait ~8s
- Attempt 5 fails → raise

Total wall time on full failure: ~15-30s. Vs. the current code's 10+ minutes (concept doc 03).

---

## Concept 4: `stop=` — when to give up

| Strategy | Stops when |
|----------|------------|
| `stop_after_attempt(n)` | after n attempts |
| `stop_after_delay(seconds)` | after total elapsed time exceeds seconds |
| `stop_never` | never (the disastrous default) |
| `stop_after_attempt(5) \| stop_after_delay(120)` | after 5 attempts OR 2 minutes, whichever first |

For LLM calls, `stop_after_attempt(5)` is conventional. The reasoning: 5 attempts × `wait_exponential_jitter(initial=1, max=60)` is a max of ~93 seconds, which is comfortably below typical request timeouts and well below user patience.

```python
from tenacity import stop_after_attempt, stop_after_delay

@retry(
    stop=stop_after_attempt(5) | stop_after_delay(120),
    ...
)
```

---

## Concept 5: `reraise=True` — preserve the original exception

By default tenacity raises `RetryError` wrapping the last exception. That's annoying for callers — the exception type they were catching changes.

```python
@retry(stop=stop_after_attempt(3))
def fails():
    raise ValueError("real cause")

try:
    fails()
except ValueError:
    print("caught")  # NOT printed
except RetryError as e:
    print(f"caught wrapper: {e.last_attempt.exception()}")  # printed
```

With `reraise=True`:

```python
@retry(stop=stop_after_attempt(3), reraise=True)
def fails():
    raise ValueError("real cause")

try:
    fails()
except ValueError:
    print("caught")  # printed!
```

**Always use `reraise=True`** unless you have a specific reason not to. It makes tenacity invisible to the rest of your code.

---

## Concept 6: `before_sleep=` — observability hooks

Without this, retries are silent. With it, every retry is logged:

```python
import logging
from tenacity import retry, before_sleep_log, retry_if_exception_type, wait_exponential_jitter, stop_after_attempt

logger = logging.getLogger(__name__)

@retry(
    retry=retry_if_exception_type(openai.RateLimitError),
    wait=wait_exponential_jitter(initial=1, max=60),
    stop=stop_after_attempt(5),
    before_sleep=before_sleep_log(logger, logging.WARNING),
    reraise=True,
)
def call_openai():
    ...
```

Sample log output:

```
WARNING:llm_interface:Retrying call_openai in 1.234 seconds as it raised RateLimitError: Rate limit exceeded.
WARNING:llm_interface:Retrying call_openai in 2.567 seconds as it raised RateLimitError: Rate limit exceeded.
```

This is invaluable for debugging "why is the user's session taking so long" tickets.

---

## Putting it together: replacing `_call_openai`'s retry block

The current code (lines 79-85):

```python
except Exception as e:
    logger.error(f"Error calling OpenAI API: {e}")
    if "rate limit" in str(e).lower():
        logger.info("Rate limit hit, backing off and retrying...")
        time.sleep(5)
        return self._call_openai(prompt, system_prompt, **kwargs)
    raise
```

Bugs (recap from concept doc 03): unbounded recursion, fragile string match, no jitter, no log on retry.

The tenacity replacement (full method):

```python
import logging
import openai
from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

logger = logging.getLogger(__name__)

class LLMInterface:
    @retry(
        retry=retry_if_exception_type((
            openai.RateLimitError,
            openai.APIConnectionError,
        )),
        wait=wait_exponential_jitter(initial=1, max=60),
        stop=stop_after_attempt(5),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    )
    def _call_openai(self, prompt: str, system_prompt: str, **kwargs) -> str:
        params = {**self.config, **kwargs}
        response = self.client.chat.completions.create(
            model=params.get("model"),
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
            temperature=params.get("temperature", 0.3),
            max_tokens=params.get("max_tokens", 1000),
        )
        return response.choices[0].message.content
```

Notice: no `try/except` in the body. The decorator handles everything. The function reads as "make the call, return the content," which is what it should be.

Behavior comparison:

| Scenario | Old code | New code |
|----------|----------|----------|
| 1 transient 429 | sleeps 5s, recurses, succeeds | waits ~1s, retries, succeeds |
| Permanent auth error | raises after 1 try | raises after 1 try (auth not in retry list) |
| Sustained 429s | 1000 stack frames, RecursionError after ~80 min | raises RateLimitError after 5 attempts (~30s) |
| 500 server error | doesn't match "rate limit", raises immediately | doesn't match retry list, raises immediately |
| Overload error (Anthropic) | doesn't match "rate limit" string, raises | matches `APIConnectionError`/`OverloadedError` if added, retries |

### Skip a step?

- Skip `reraise=True`: callers catching `openai.RateLimitError` see `tenacity.RetryError` instead. They didn't update their except clauses. Their error handling silently breaks.
- Skip the `wait=` argument: tenacity defaults to `wait_none` — retries instantly. You hammer the API as fast as it can refuse you. The provider may extend your rate-limit window in retaliation.
- Skip `stop=`: defaults to `stop_never`. Your container never stops retrying. Same bug as today, with extra steps.
- Skip `before_sleep=`: retries are invisible in logs. "Why was that request slow?" is unanswerable.

### Multi-method dedup

The `@retry` decorator can be assigned to a variable and reused:

```python
_RETRY_LLM = retry(
    retry=retry_if_exception_type((
        anthropic.RateLimitError, anthropic.APIConnectionError,
        openai.RateLimitError, openai.APIConnectionError,
    )),
    wait=wait_exponential_jitter(initial=1, max=60),
    stop=stop_after_attempt(5),
    before_sleep=before_sleep_log(logger, logging.WARNING),
    reraise=True,
)

class LLMInterface:
    @_RETRY_LLM
    def _call_openai(self, ...): ...

    @_RETRY_LLM
    def _call_anthropic(self, ...): ...

    @_RETRY_LLM
    def _call_anthropic_with_pdf(self, ...): ...

    @_RETRY_LLM
    def _call_anthropic_with_images(self, ...): ...
```

One source of truth for the retry policy. Tweak it in one place — all four call sites update.

---

## Concept 7: tenacity is sync- and async-compatible

```python
from tenacity import retry, retry_if_exception_type, stop_after_attempt

@retry(retry=retry_if_exception_type(httpx.ReadTimeout), stop=stop_after_attempt(3), reraise=True)
async def fetch():
    async with httpx.AsyncClient() as c:
        r = await c.get("https://example.com")
        return r.text
```

Tenacity detects the function is `async def` and awaits the call. Same decorator, no different import. This is relevant if any of `LLMInterface` methods become async later.

---

## Hand-rolled vs tenacity — choosing for M2

The ROADMAP frames this as a decision point. Both are viable; here's the honest comparison.

### Hand-rolled

```python
def _with_retry(self, callable_, max_attempts=5, base_delay=1.0, max_delay=60.0):
    last_exc = None
    for attempt in range(max_attempts):
        try:
            return callable_()
        except (anthropic.RateLimitError, openai.RateLimitError) as e:
            last_exc = e
            if attempt == max_attempts - 1:
                raise
            delay = min(base_delay * (2 ** attempt), max_delay)
            jitter = random.uniform(0, delay * 0.1)
            logger.warning(f"Retry {attempt+1}/{max_attempts} in {delay+jitter:.1f}s: {e}")
            time.sleep(delay + jitter)
    raise last_exc  # unreachable, but mypy is happier
```

**Pros:** no dependency. ~15 lines. Easy to test. You see exactly what happens.
**Cons:** you'll re-implement features tenacity has (call statistics, retry_state introspection, async support) the moment you need them.

### Tenacity

**Pros:** battle-tested across hundreds of OSS projects. Idiomatic in Python LLM code. One-line decorator. Sync/async out of the box. Observability hooks built-in.
**Cons:** one more dependency. Slightly higher cognitive load for first-time readers ("what does `wait_exponential_jitter` actually compute?").

### Recommendation

For this codebase: **tenacity**. The four `_call_*` methods all need the same retry policy; tenacity makes that one decorator. Hand-rolled is fine when the retry pattern is unique to one call site; here it's not.

---

## Common Mistakes

- **Forgetting `reraise=True`.** Callers' except clauses break silently.
- **Using `retry=retry_if_exception_type(Exception)`.** Same bug as today's `except Exception` — programming errors get retried alongside rate limits. Be specific.
- **Setting `stop=stop_after_attempt(100)`.** That's "unbounded for human-scale operations." 5 is plenty for LLM rate limits; 10 for transient network errors; never more.
- **Skipping jitter under load.** Without jitter, simultaneous failures resync into thundering herds against the same provider.
- **Using `wait_fixed` for API retries.** API rate limiters interpret your steady cadence as continued aggressive load and may extend your timeout. Exponential signals "I'm slowing down."
- **Calling `time.sleep(0.1)` between attempts to "be polite."** That's a `wait_fixed(0.1)` and it's not exponential. Tenacity is right; your gut feel is wrong.

---

## References (not required reading)

- Tenacity docs: https://tenacity.readthedocs.io/
- Source on GitHub: https://github.com/jd/tenacity
- AWS Architecture Blog on jitter: https://aws.amazon.com/blogs/architecture/exponential-backoff-and-jitter/
- Anthropic SDK error reference: https://github.com/anthropics/anthropic-sdk-python (see `_exceptions.py`)
- OpenAI SDK error reference: https://github.com/openai/openai-python (see `_exceptions.py`)

Source files this doc anticipates rewriting:

- `modules/llm_interface.py:54-117` (the two simple `_call_*` methods, post-M2)
- `modules/llm_interface.py:230-301` and `461-520` (the two complex `_call_*` methods, post-M2)
