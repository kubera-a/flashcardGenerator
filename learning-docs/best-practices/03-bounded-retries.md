# Best Practice 03 — Bounded Retries with Exponential Backoff and Jitter

**Every retry policy must be bounded in attempts, exponential in wait time, jittered to avoid thundering herds, and observable in logs.** Unbounded retry is a process-killing bug, not a defensive feature.

---

## Why this matters in flashcardGenerator

The current `modules/llm_interface.py` implements retry as **recursive self-call with `time.sleep(5)`**. Concept doc 03 explained why this is a P1 bug, not a code smell. This best-practice doc is the prescription: how to do retry right anywhere in the codebase, in all future code.

---

## The four properties of a sane retry policy

| Property | Why it matters | Failure mode if missing |
|----------|----------------|--------------------------|
| **Bounded attempts** | Cap the total number of tries | Infinite retries; your worker thread is wedged |
| **Exponential backoff** | Wait grows over time; relieves load on the failing dependency | Constant retries hammer a struggling service |
| **Jitter** | Spreads out simultaneous retries from different processes | Thundering herd; all clients retry at the same instant |
| **Observability** | Every retry logged | Silent retries; "why is this slow?" is unanswerable |

---

## The anti-pattern (current code)

```python
# modules/llm_interface.py:79-85
except Exception as e:
    logger.error(f"Error calling OpenAI API: {e}")
    if "rate limit" in str(e).lower():
        logger.info("Rate limit hit, backing off and retrying...")
        time.sleep(5)
        return self._call_openai(prompt, system_prompt, **kwargs)
    raise
```

Failures vs the four properties:

| Property | Status |
|----------|--------|
| Bounded attempts | **No.** Recursion has no max-depth. |
| Exponential backoff | **No.** Constant 5s. |
| Jitter | **No.** Constant 5s. |
| Observability | **Partial.** Logs "Rate limit hit" but doesn't number retries or report attempt count on success. |

Failure scenario: under sustained 429s, the call stack grows by one frame every 5 seconds for ~80 minutes before Python's recursion limit (1000) kills it. Each frame holds the closure including possibly large base64 PDF data. This isn't theoretical — it's "what happens when Anthropic has a busy hour."

---

## The recommended pattern (hand-rolled)

If you don't want a dependency:

```python
import logging
import random
import time
from typing import TypeVar, Callable

T = TypeVar("T")
logger = logging.getLogger(__name__)

def with_retry(
    callable_: Callable[[], T],
    *,
    retry_on: tuple[type[Exception], ...],
    max_attempts: int = 5,
    base_delay: float = 1.0,
    max_delay: float = 60.0,
) -> T:
    """Call `callable_`, retrying on listed exceptions with exponential backoff + jitter."""
    last_exc: Exception | None = None
    for attempt in range(max_attempts):
        try:
            return callable_()
        except retry_on as e:
            last_exc = e
            if attempt == max_attempts - 1:
                logger.error(f"Giving up after {max_attempts} attempts: {e}")
                raise
            delay = min(base_delay * (2 ** attempt), max_delay)
            jitter = random.uniform(0, delay * 0.1)
            logger.warning(
                f"Retry {attempt + 1}/{max_attempts} in {delay + jitter:.1f}s "
                f"(error: {type(e).__name__}: {e})"
            )
            time.sleep(delay + jitter)
    # unreachable but mypy is happier
    assert last_exc is not None
    raise last_exc
```

Usage:

```python
import anthropic
import openai

def _call_anthropic(self, prompt, system_prompt, **kwargs):
    return with_retry(
        lambda: self.client.messages.create(
            model=self.config["model"],
            system=system_prompt,
            messages=[{"role": "user", "content": prompt}],
            ...
        ).content[0].text,
        retry_on=(anthropic.RateLimitError, anthropic.APIConnectionError),
    )
```

Wait sequence:
- Attempt 1 fails → wait ~1.0s + jitter
- Attempt 2 fails → wait ~2.0s + jitter
- Attempt 3 fails → wait ~4.0s + jitter
- Attempt 4 fails → wait ~8.0s + jitter
- Attempt 5 fails → raise

Total max wall time on full failure: ~15-30 seconds. Compare to today's 80 minutes.

---

## The recommended pattern (`tenacity`)

If you accept the dependency:

```python
import logging
import anthropic
import openai
from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

logger = logging.getLogger(__name__)

_RETRY_LLM = retry(
    retry=retry_if_exception_type((
        anthropic.RateLimitError,
        anthropic.APIConnectionError,
        openai.RateLimitError,
        openai.APIConnectionError,
    )),
    wait=wait_exponential_jitter(initial=1, max=60),
    stop=stop_after_attempt(5),
    before_sleep=before_sleep_log(logger, logging.WARNING),
    reraise=True,
)

class LLMInterface:
    @_RETRY_LLM
    def _call_anthropic(self, prompt, system_prompt, **kwargs):
        response = self.client.messages.create(...)
        return response.content[0].text
```

Concept doc 05 covers tenacity in depth. The advantage over hand-rolled: less code, sync/async support, observability hooks built in, battle-tested.

---

## Calibrating the parameters

`max_attempts=5`, `base_delay=1`, `max_delay=60` are this codebase's recommended defaults. Why these numbers:

- **`max_attempts=5`**: Enough to ride out brief transients (a single 429, a brief network hiccup) but bounded enough that total wall time stays under a minute. More attempts buys you little: by attempt 5 the service is either back or it's not coming back soon.
- **`base_delay=1`**: First retry is 1s — long enough that immediate-retry doesn't hammer the service, short enough that humans don't notice.
- **`max_delay=60`**: Cap so attempt 5 doesn't wait 16 seconds and attempt 6 doesn't wait 32. Without a cap, exponential climbs into multi-minute waits.
- **`jitter=10%`**: Adds 0-10% random to each delay. Enough to break synchronization between simultaneous failures, not so much it dominates.

If you're integrating with a slower-moving service (e.g., a bulk import that takes 2 minutes), bump `max_attempts` to 10 and `max_delay` to 300. Don't change the multiplier.

For something fast and idempotent (a DB read), `max_attempts=3` is plenty.

---

## When NOT to retry

A non-exhaustive list of operations that should fail-fast, no retry:

- **Authentication failures.** Bad API key isn't going to fix itself. Retrying just delays the user from seeing the real error.
- **400-level errors that aren't 408 or 429.** Bad request, validation error — retrying without changing the input is pointless.
- **Programming errors.** `KeyError`, `AttributeError`, `TypeError`. Don't catch them; let them crash and be logged.
- **Operations with side effects that aren't idempotent.** "Send email" should not retry blindly — you'll send three emails. Either make it idempotent (with a deduplication key) or don't retry.

Tenacity makes "what to retry on" explicit via `retry_if_exception_type`. The hand-rolled version makes it explicit via the `retry_on` tuple. **Specificity is the safety mechanism.**

---

## Putting it together: a route-to-LLM-call retry budget

A user-facing HTTP request budgets are roughly:
- Frontend → Backend: ~100ms typical, ~5s timeout
- Backend → LLM: 600s (the configured `httpx.Timeout`)

If the LLM call is wrapped in retries, you must keep total elapsed within the LLM-side timeout, otherwise:
- Tenacity gives up after 5 attempts (~30s).
- The 6th `time.sleep(N)` would block the worker without re-checking the LLM.

This is fine. The retry budget (max ~30s) sits comfortably within the LLM call timeout (600s).

But: **never wrap retries inside an FE-facing synchronous request without thinking about budget.** A user clicking "Generate" doesn't want to wait 30 seconds. The current architecture solves this by running LLM calls in a `BackgroundTasks` worker — the response returns immediately and the slow work happens out-of-band. Retries inside the background task can be up to ~30s without touching the user-facing latency.

For a future synchronous endpoint (e.g., the `auto-correct` endpoint runs LLM inline?), reconsider: does the user actually want 5 retries before seeing an error? Maybe `max_attempts=2` is right there.

### Worked scenario: 4 concurrent uploads on a flaky day

Four users upload PDFs at 9:03am. Anthropic is at 90% capacity, 50% of requests get 429.

**Without bounded retry (current code):**
- Each background task recurses. Average 4-5 retries each before a success or stack growth.
- Workers tied up 30-60s each.
- One unlucky session hits 100 retries, eats 8 minutes of worker time, eventually crashes.
- Logs are 200+ lines of "rate limit hit" with no progress signal.

**With bounded + jittered retry (recommended):**
- Each task retries up to 5 times with jittered exponential backoff.
- Jitter spreads the simultaneous retries across attempt windows — Anthropic doesn't see all 4 retrying at the same instant.
- Worst case: one session takes ~30s and gives up; user sees clean error and can retry manually 5 minutes later.
- Logs: 5-10 lines of "Retry N/5 in Xs" plus a final result line per session. Easy to grep for failures.

---

## Common Mistakes

- **`max_attempts=10` with `base_delay=0.1`**: total time is still ~50 seconds in the worst case but with 10 attempts you're hammering. The exponent matters more than the count.
- **`max_attempts=100`**: practically unbounded. The user won't wait 100 retries × 60s = 100 minutes.
- **`base_delay=0` ("immediate retry once before backoff")**: a special case some libraries support. Almost never useful for API calls — if the request just failed, retrying instantly with the same payload almost always fails again. The exception is local-cluster network blips.
- **Ignoring `Retry-After` headers**: HTTP 429 and 503 sometimes carry a `Retry-After` header indicating how long the server wants you to wait. Ideally, your retry logic respects it. Tenacity supports this via custom `wait` strategies; hand-rolled requires extra code. For flashcardGenerator's scope (single-user, occasional rate limit), the standard exponential backoff is sufficient.
- **Retrying non-idempotent operations.** `client.messages.create(...)` is idempotent in the sense that two identical calls produce two identical *charges* — Anthropic may rate-limit you for the second one. For LLM completions this is fine (you get nondeterministic but valid output either way). For "send a notification email," stop and rethink.
- **Not preserving the original exception on give-up.** If your wrapper raises a generic `RetryFailed` instead of the underlying `RateLimitError`, callers can't distinguish "we hit the rate limit and gave up" from "we hit a config error and gave up." Use `reraise=True` (tenacity) or `raise from` (manual).
- **Mocking out `time.sleep` in tests but forgetting to mock the SDK to also fail-then-succeed.** Tests that "exercise the retry path" must arrange a sequence of failures + a success via `side_effect=[Error, Error, ok_response]`. Without that, tests pass on the first attempt and the retry code never runs.

---

## References

- AWS Architecture Blog: Exponential Backoff and Jitter — https://aws.amazon.com/blogs/architecture/exponential-backoff-and-jitter/
- Tenacity documentation — https://tenacity.readthedocs.io/
- "Timeouts, retries, and backoff with jitter" (Amazon Builder's Library) — https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/
- Google SRE book on overload handling — https://sre.google/sre-book/handling-overload/

This codebase's relevant files:

- `modules/llm_interface.py:79-85, 111-117, 293-301, 512-520` (the four anti-pattern sites)
- `pyproject.toml` (where `tenacity` will be added in M2 if adopted)
- `modules/anki_connect.py:30-66` (HTTP retries — currently no retry; another candidate for this pattern)
