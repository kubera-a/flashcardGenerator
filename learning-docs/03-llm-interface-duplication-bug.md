# 03 — Why the LLM-Interface Duplication Is a Real Bug, Not Just Smell

`modules/llm_interface.py` has four near-identical retry blocks and three near-identical JSON-fence-stripping blocks. The naive read is "code smell, refactor when convenient." That read is wrong.

The duplication encodes a **process-killing reliability bug**, plus a **fragile error-detection contract**. M2 in `ROADMAP.md` is not a cleanup task — it's a correctness fix.

This document explains why, in enough detail that you can defend the M2 schedule against any "we don't have time, let's skip it" pressure.

---

## Why this matters

If you treat M2 as cosmetic, you'll deprioritize it and ship the bug into more places. If you write tests in M5 against the existing recursive code, your tests will pass while the bug lives unobserved. The right mental model: **M2 is a P1 bug fix labeled as a refactor**.

The signal you've internalized this: when someone says "rate limits are flaky today," your first thought is "did our process die?" not "let's tune the sleep value."

---

## Bug 1: Recursive retry with no max depth

Look at `_call_openai` (line 79-85):

```python
except Exception as e:
    logger.error(f"Error calling OpenAI API: {e}")
    if "rate limit" in str(e).lower():
        logger.info("Rate limit hit, backing off and retrying...")
        time.sleep(5)
        return self._call_openai(prompt, system_prompt, **kwargs)
    raise
```

The retry mechanism is a **recursive self-call**. Identical pattern in `_call_anthropic` (line 111-117), `_call_anthropic_with_pdf` (line 293-301), `_call_anthropic_with_images` (line 512-520) — four sites total.

### What goes wrong under sustained 429s

Imagine the API enters an extended rate-limit window — a noisy neighbor on the same Anthropic org, an org-wide quota near exhaustion, OpenAI's default-tier limits during a regional spike. Real conditions, not hypothetical.

Each call:
1. Calls Anthropic → gets 429.
2. `time.sleep(5)`.
3. Returns `self._call_anthropic(...)` — i.e., **calls itself recursively**.

The Python call stack grows by one frame per retry. Default Python recursion limit: **1000**. At 5 seconds per retry, that's **83 minutes** before `RecursionError`. Long before that:

- Memory growth. Each frame holds the local closure (prompts, params, kwargs — including possibly large base64 PDF data!). At 4MB per frame and 1000 frames, that's 4GB of RAM held just to "wait."
- The thread is blocked. In FastAPI's `BackgroundTasks` model, the worker thread is unable to process any other session.
- The DB session held by the background task is open the whole time, holding a SQLite WAL connection, blocking other writers (with the 30s timeout in `database.py` you'll see `database is locked` errors elsewhere).
- Logs fill up with "Rate limit hit, backing off and retrying..." with no upper bound.

### Why it's a real bug, not a hypothetical

This isn't "if a black swan event happens." It's "if the user uploads a 60-page PDF on the day Anthropic is having capacity issues." The current code makes the **failure mode worse** than not retrying at all. A single 429 chain on one session can wedge the worker thread for tens of minutes; a second concurrent upload during that window queues up and hits the same wall when the first finally raises.

### The fix (M2)

Bounded exponential backoff with jitter, using either hand-rolled logic or `tenacity`:

```python
# Hand-rolled, what M2 likely lands
def _with_retry(callable_, *, max_attempts=5, base_delay=1.0, max_delay=60.0):
    for attempt in range(max_attempts):
        try:
            return callable_()
        except (anthropic.RateLimitError, openai.RateLimitError) as e:
            if attempt == max_attempts - 1:
                raise
            delay = min(base_delay * (2 ** attempt), max_delay)
            jitter = random.uniform(0, delay * 0.1)
            logger.info(f"Rate limited, sleeping {delay+jitter:.1f}s (attempt {attempt+1}/{max_attempts})")
            time.sleep(delay + jitter)
```

Or via tenacity:

```python
from tenacity import retry, retry_if_exception_type, wait_exponential_jitter, stop_after_attempt

@retry(
    retry=retry_if_exception_type((anthropic.RateLimitError, openai.RateLimitError)),
    wait=wait_exponential_jitter(initial=1, max=60),
    stop=stop_after_attempt(5),
    reraise=True,
)
def _do_call():
    return self.client.messages.create(...)
```

Either way: bounded attempts, bounded total time, no stack growth.

---

## Bug 2: String-matched error detection

The condition for "is this a rate limit error" is:

```python
if "rate limit" in str(e).lower():
```

Three things wrong with this:

### 2a. SDK error messages drift between versions

When `anthropic` 0.18 said "Rate limit exceeded," it matched. When `anthropic` 0.40 says "Request rate limited" or `429 Too Many Requests`, the substring "rate limit" might still match — but `0.55` could decide to throw something more pleasant like "Quota exhausted, please try later" with no "rate limit" substring at all.

The user's `pyproject.toml` has loose pins; an SDK upgrade can silently turn rate-limit retries into hard failures. There is **zero test coverage** that would catch this regression because nothing exercises the rate-limit path.

### 2b. Other 429-shaped errors aren't caught

OpenAI raises `RateLimitError` for tokens-per-minute exhaustion, but it can raise distinct errors for tokens-per-day exhaustion or context-too-long. None of these are necessarily "rate limit" in the string. Ditto Anthropic's `OverloadedError` for server-side capacity exhaustion — fundamentally a backoff-and-retry condition, but the message says "Overloaded" not "rate limit."

The fix to **only catch `RateLimitError`** would miss `OverloadedError`. So the typed-exception fix is `except (RateLimitError, OverloadedError, APIStatusError)` plus discriminating on `status_code == 429`.

### 2c. False positives

A user prompt or document containing "Note: this product is rate-limited to 100 calls per second" can echo back in an error message (e.g., "Failed to process: Note: this product is rate-limited..."). The `str(e).lower()` matches "rate limit" and we retry. We retry an error that wasn't a rate-limit. The cost: extra latency on a permanent failure, plus stack growth (compounding bug 1).

### The fix

Catch the typed exceptions the SDKs export:

```python
import anthropic
import openai

try:
    response = self.client.messages.create(...)
except anthropic.RateLimitError:
    # bounded retry
except anthropic.APIStatusError as e:
    if e.status_code == 429:
        # bounded retry
    else:
        raise
```

The SDKs are explicitly designed so error types are the public contract. They are documented and stable. String matching is none of those things.

---

## Bug 3: JSON-fence stripping that silently breaks

Three functions extract JSON from the LLM response:

```python
# generate_structured_output (line 184-188)
response = response.strip()
if response.startswith("```json"):
    response = response.split("```json")[1]
if response.endswith("```"):
    response = response.rsplit("```", 1)[0]
```

Identical logic in `generate_structured_from_pdf` (line 415-419) and `generate_structured_from_markdown` (line 584-588).

### What's wrong

`response.split("```json")[1]` takes index 1 — but `split` returns a list of *all* parts. If the response contains the literal string ```json` more than once (e.g., the LLM happily emitted a nested ```json ... ``` block inside an explanation), you only get part 1, dropping any subsequent content. If the closing ``` happens to be inside the JSON content (e.g., a code-comment field with `"// see ```python ..."`), `rsplit("```", 1)[0]` truncates the JSON mid-field, producing `JSONDecodeError`.

This isn't theoretical: prompt-evolution flows ask the LLM to suggest improved prompts, and improved prompts often contain examples that themselves have ``` markers. We've patched against this by escaping examples in the prompt template, but the logic is fragile.

### The fix (M2 or follow-up)

A real JSON extractor:

```python
def _extract_json_from_response(response: str) -> dict:
    response = response.strip()
    # Try the simple case first
    try:
        return json.loads(response)
    except json.JSONDecodeError:
        pass
    # Strip markdown fences
    fence_match = re.match(r"^```(?:json)?\s*\n(.*?)\n```\s*$", response, re.DOTALL)
    if fence_match:
        return json.loads(fence_match.group(1))
    # Last resort: find the outermost {...} or [...]
    start = response.find("{")
    end = response.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(response[start:end+1])
    raise json.JSONDecodeError(f"No JSON found in response", response, 0)
```

Plus: this lives in **one** place after M2, called by all three structured-output methods. Today, fixing the extractor means editing it three times.

---

## Putting it together: a single rate-limit-induced incident

Imagine: production user uploads a 50-page PDF at 9:03am. Anthropic is at 95% capacity utilization on the user's tier. The 9:04 batch of 8 chunks all 429.

**Today's behavior:**

1. Background worker calls `_call_anthropic` → 429.
2. Sleeps 5s, recursive call → 429.
3. Sleeps 5s, recursive call → 429.
4. ... repeat ...
5. ~10 minutes in, `RecursionError` somewhere in the SDK because the Python interpreter limit kicks in. The worker thread crashes the background task.
6. Session marked FAILED by the outer `try/except` in `process_pdf_and_generate_cards`. User sees "failed" with no useful message.
7. Logs contain ~120 "Rate limit hit, backing off and retrying..." lines — exactly nobody reads them.
8. User retries. Same thing happens because Anthropic is still loaded.

**Post-M2 behavior:**

1. Background worker calls `_call_anthropic` (deduped, typed-exception, bounded retry).
2. 429 → `tenacity` waits 1s + jitter → 429.
3. Wait 2s + jitter → 429.
4. Wait 4s + jitter → 429.
5. Wait 8s + jitter → 429.
6. Wait 16s → 429. **stop_after_attempt(5)** raises the original `RateLimitError`.
7. The outer `try/except` in `process_pdf_and_generate_cards` marks session FAILED. ~31s elapsed instead of 10 minutes.
8. User retries 5 minutes later when Anthropic's capacity has recovered, succeeds.

The visible difference: **31 seconds of failure vs. 10 minutes of process death**. Plus: zero stack growth, zero base64-PDF-data held in 1000 frames, zero held DB connections.

---

## What changes across the four call sites today

To convince yourself this is fixable in M2 without behavior regression, check that the four `_call_*` methods differ in essentially **one** parameter:

| Method | Builds `messages.create` params from | Notes |
|--------|--------------------------------------|-------|
| `_call_openai` | text-only | OpenAI `chat.completions.create` shape |
| `_call_anthropic` | text-only | Anthropic `messages.create` shape |
| `_call_anthropic_with_pdf` | document + (optional images) + text | Anthropic only |
| `_call_anthropic_with_images` | (image)+ + text | Anthropic only |

The retry/error-handling logic is identical in all four. The fix is to extract the retry decorator and the JSON extractor, leaving each `_call_*` method with just its specific `client.method(...)` invocation.

After M2, the diff for adding a new feature (e.g., a new `temperature` policy, a logging hook) shrinks from "edit 4 places identically" to "edit 1 place."

---

## Common Mistakes

- **Defending the recursive form as "elegant" because it has no loop.** Recursion in Python is not tail-call-optimized; this isn't Scheme. Recursive retry is unconditionally wrong outside small bounded depths.
- **Patching one of the four call sites to "fix the bug."** All four must change in lockstep or the next provider you write will copy the broken pattern.
- **Adding `max_attempts=10` without exponential backoff.** Then under sustained 429s you hammer the API at constant 5-second intervals for 50 seconds — Anthropic's rate limiter sees you as not slowing down and may extend your timeout. Exponential matters.
- **Catching `Exception` because "what if the SDK throws something new?"** That's exactly the bug — broad excepts hide failures. If a new exception type appears, you want it to surface, not be silently retried.

---

## References

- `tenacity` docs: https://tenacity.readthedocs.io/
- Anthropic SDK error types: https://github.com/anthropics/anthropic-sdk-python (search for `class RateLimitError` and `class OverloadedError`)
- OpenAI SDK error types: https://github.com/openai/openai-python (search for `class RateLimitError` in `_exceptions.py`)
- The classic essay on exponential backoff: https://en.wikipedia.org/wiki/Exponential_backoff (yes, Wikipedia is fine for this)

Source files:

- `modules/llm_interface.py:79-85` (`_call_openai` retry block)
- `modules/llm_interface.py:111-117` (`_call_anthropic` retry block)
- `modules/llm_interface.py:293-301` (`_call_anthropic_with_pdf` retry block)
- `modules/llm_interface.py:512-520` (`_call_anthropic_with_images` retry block)
- `modules/llm_interface.py:184-188`, `415-419`, `584-588` (three JSON-fence-strip duplicates)
