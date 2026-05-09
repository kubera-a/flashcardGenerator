# 09 — LLM Provider Abstraction, Prompt Evolution, AnkiConnect vs CSV Export

Three smaller concepts that the codebase touches but the earlier docs only hint at. Each is a self-contained pattern worth understanding because future changes may pull on any of them.

---

## Why this matters

The ROADMAP's "Elevate" section calls out `LLMInterface` as a candidate for the Strategy pattern (after a third provider is added). The prompt-evolution loop is the project's most distinctive design choice — most flashcard generators don't have one — and the export split (CSV vs AnkiConnect) is the kind of feature that's invisible until you need to add a third export path. Treating these as one-paragraph trivia is how they atrophy.

---

## Part 1: LLM provider abstraction

### Concept 1.1 — today's design: a single class, capability flags, branchy methods

```python
# modules/llm_interface.py:27-52
class LLMInterface:
    def __init__(self, provider: str = DEFAULT_LLM_PROVIDER):
        self.provider = provider.lower()
        self.config = LLM_CONFIG.get(self.provider, {})
        if self.provider == "openai":
            self.client = openai.OpenAI(api_key=OPENAI_API_KEY)
        elif self.provider == "anthropic":
            self.client = Anthropic(api_key=ANTHROPIC_API_KEY)
        else:
            raise ValueError(f"Unsupported LLM provider: {provider}")
```

One class, two clients, branching at runtime. Capability is exposed via:

```python
def supports_native_pdf(self) -> bool:
    return self.provider == "anthropic"
```

The method `generate_completion` branches:

```python
def generate_completion(self, prompt, system_prompt, **kwargs):
    if self.provider == "openai":
        return self._call_openai(prompt, system_prompt, **kwargs)
    elif self.provider == "anthropic":
        return self._call_anthropic(prompt, system_prompt, **kwargs)
```

This works. It's three lines of branching for two providers. The price you pay is the proliferation of `_call_anthropic_with_X` methods that have no openai counterpart — the abstraction leaks.

### Concept 1.2 — the Strategy pattern alternative (post-M2 elevate item)

```python
from typing import Protocol

class LLMClient(Protocol):
    """The contract every provider implements."""
    supports_native_pdf: bool
    supports_images: bool

    def generate_completion(self, prompt: str, system_prompt: str, **kwargs) -> str: ...
    def generate_structured(self, prompt: str, output_format: dict, **kwargs) -> dict: ...
    def generate_from_pdf(self, pdf_path, prompt: str, **kwargs) -> str: ...
    # native_pdf-only methods raise NotImplementedError on providers that don't support it


class AnthropicClient:
    supports_native_pdf = True
    supports_images = True

    def __init__(self, api_key: str):
        self.client = Anthropic(api_key=api_key)

    @_RETRY_LLM
    def generate_completion(self, prompt, system_prompt, **kwargs):
        ...

    @_RETRY_LLM
    def generate_from_pdf(self, pdf_path, prompt, **kwargs):
        ...


class OpenAIClient:
    supports_native_pdf = False
    supports_images = False

    def __init__(self, api_key: str):
        self.client = openai.OpenAI(api_key=api_key)

    @_RETRY_LLM
    def generate_completion(self, prompt, system_prompt, **kwargs):
        ...

    def generate_from_pdf(self, pdf_path, prompt, **kwargs):
        # Fallback: extract text first
        from modules.pdf_processor import PDFProcessor
        text = PDFProcessor().process_pdf(pdf_path)
        return self.generate_completion(f"{prompt}\n\nContent:\n{text}", **kwargs)
```

Then a tiny factory:

```python
def make_llm_client(provider: str) -> LLMClient:
    if provider == "openai":
        return OpenAIClient(api_key=OPENAI_API_KEY)
    if provider == "anthropic":
        return AnthropicClient(api_key=ANTHROPIC_API_KEY)
    raise ValueError(f"Unknown provider {provider}")
```

`LLMInterface` either becomes a thin facade or disappears entirely, replaced by `make_llm_client(provider)` at the call sites.

### When to actually adopt this

The ROADMAP's "Decision recorded" line: **default `naive-first`** — first dedupe via M2 (helpers shared between providers), then evaluate. The threshold for adopting Strategy: **a third provider** (Gemini, local Ollama, Cohere). Two providers, the if-else is fine. Three or more, the dispatch dict (`PROVIDERS = {...}`) reads cleaner than nested elifs and keeps each provider's quirks isolated.

### Capability as data, not method dispatch

Notice in the Strategy version: `supports_native_pdf` is a **class attribute** rather than a method:

```python
class AnthropicClient:
    supports_native_pdf = True
```

vs today's:

```python
def supports_native_pdf(self) -> bool:
    return self.provider == "anthropic"
```

The class-attribute version is queryable without instantiating, can be checked statically, and doesn't tempt you to add side effects (a method-shaped capability check is a place where some future contributor adds a network probe).

---

## Part 2: the prompt evolution loop

### Concept 2.1 — what it is

Every generation session uses the currently-active generation prompt (stored in the `prompt_versions` table). When users review cards, they reject some, edit some, approve some. The rejection feedback (free-text + a `RejectionType` enum) is stored on `card_rejections`. When the user finalizes a session, a background task analyzes the patterns and asks an LLM to propose an improved prompt.

```python
# backend/services/prompt_evolution_service.py:28
def analyze_session_and_generate_suggestion(
    session_id: int, llm_provider: str = "openai", db: Session | None = None
) -> PromptSuggestion | None:
    db = SessionLocal()
    try:
        cards = db.query(Card).filter(Card.session_id == session_id).all()
        approved = [c for c in cards if c.status == CardStatus.APPROVED.value]
        rejected = [c for c in cards if c.status == CardStatus.REJECTED.value]
        edited = [c for c in cards if c.status == CardStatus.EDITED.value]

        if not rejected and not edited:
            return None  # nothing to learn from

        rejection_patterns = _analyze_rejection_patterns(db, rejected)
        gen_prompt = get_active_prompt(db, PromptType.GENERATION)

        suggestion_data = _generate_prompt_improvement(
            llm_provider=llm_provider,
            current_prompt=gen_prompt,
            rejection_patterns=rejection_patterns,
            approved_examples=approved[:5],
            rejected_examples=rejected[:5],
        )
        # ... save PromptSuggestion to DB
```

The suggestion shows up on `PromptsPage.tsx`. The user reviews, accepts (which marks the new version as active for future sessions) or rejects. The next session uses the new prompt.

### Concept 2.2 — why it's interesting

It's a **closed feedback loop using the LLM to improve its own prompt**. Common in production LLM apps but rarely written from scratch — typically LLM-Eval frameworks (LangSmith, PromptLayer) provide it. This codebase implements a minimal version inline.

The pattern's three steps:

1. **Capture user judgments** as structured data (rejection type + reason text).
2. **Aggregate** — count rejection types, find frequent reason words via `Counter`.
3. **Ask the LLM** — given the current prompt, the rejection patterns, and a few approved/rejected examples, propose an improved prompt.

The LLM call gets a careful template: "here's the current prompt, here's what users rejected and why, propose an improved prompt that addresses these issues."

### Concept 2.3 — versioning and rollback

`PromptVersion` rows have a `version` integer, a `is_active` flag (only one active per type), and the prompt text. Suggestions become new versions when accepted; old versions remain in the DB. You can roll back by re-activating any prior version — accepted suggestions don't destroy history.

The rollback safety net matters: if a suggestion makes cards worse, you find out within a session or two, and rolling back is a one-click operation. Without versioning, prompt-evolution would be a one-way ratchet.

### Concept 2.4 — when not to do this

A naive prompt-evolution loop is not idempotent — if every session triggers a new suggestion that's accepted blindly, prompts drift. flashcardGenerator avoids this by:

- Requiring the user to manually accept suggestions (no auto-apply).
- Only suggesting when there are rejected/edited cards (no rejections → no proposal).
- Keeping all versions, so any drift is reversible.

If you remove these guardrails (auto-accept, no version table) you have an LLM mutating its own behavior in a feedback loop with humans only loosely in it. That's a different system with different failure modes.

---

## Part 3: AnkiConnect vs CSV export

### Concept 3.1 — two paths, same end goal

flashcardGenerator can produce Anki cards two ways:

1. **CSV download.** Frontend triggers `POST /api/v1/export/{session_id}`, backend writes a CSV under `data/exports/<deck_tag>/cards.csv` with image files alongside, frontend downloads. User imports manually into Anki via "Import File."
2. **AnkiConnect push.** Frontend triggers `POST /api/v1/export/{session_id}/anki`. Backend talks directly to a running Anki instance via the AnkiConnect addon over `localhost:8765`. Backend creates the deck, stores media, adds notes — all programmatic.

### Concept 3.2 — the CSV path

Code path: `card_service.export_to_csv(session_id)` → write CSV → return path.

The CSV format (simplified):

```csv
"front","back","tags"
"What is X?","X is the foobar","auto_generated software_engineering"
"<img src='figure_1.png'>What does this show?","A diagram of Y","..."
```

Image references get rewritten from `[IMAGE: figure_1.png]` (the LLM's output format) to `<img src="figure_1.png">` (Anki's expected format) before write.

The user imports via Anki's UI and is responsible for:
- Copying images into Anki's `collection.media/` folder (or running `scripts/sync_to_anki.sh`).
- Checking "Allow HTML in fields" so the `<img>` tags render.

This path works on every Anki install. No addons required.

### Concept 3.3 — the AnkiConnect path

Code path: `modules/anki_connect.py` provides a thin httpx-based client.

```python
# modules/anki_connect.py:24
class AnkiConnectClient:
    def __init__(self, url: str = "http://127.0.0.1:8765"):
        self.url = url

    async def _request(self, action: str, params: dict | None = None) -> any:
        payload = {"action": action, "version": ANKI_CONNECT_VERSION}
        if params:
            payload["params"] = params
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0)) as client:
            response = await client.post(self.url, json=payload)
            response.raise_for_status()
        # ... unwrap result
```

Actions used:
- `createDeck` — make sure the target deck exists.
- `storeMediaFile` — upload an image to `collection.media/`, returning the canonical filename Anki uses.
- `addNotes` — bulk-create notes with rewritten image references.

The AnkiConnect addon (https://ankiweb.net/shared/info/2055492159) listens on `127.0.0.1:8765` by default. Inside Docker, the URL becomes `host.docker.internal:8765` — see `config/settings.py:79`:

```python
ANKI_CONNECT_URL = os.getenv("ANKI_CONNECT_URL", "http://host.docker.internal:8765")
```

This is one of the few env-driven settings in the project; M3 generalizes the pattern.

### Concept 3.4 — comparison

| Concern | CSV | AnkiConnect |
|---------|-----|-------------|
| Anki must be running | No | Yes |
| Addon required | No | Yes (#2055492159) |
| User clicks involved | Many (open Anki, import, configure) | One (button in app) |
| Image handling | Manual or script | Automatic via `storeMediaFile` |
| Failure modes | None really — if CSV writes, you have it | "Cannot connect to Anki", timeouts |
| Where state lives | Filesystem (`data/exports/`) | Anki's own DB |

The CSV path is the always-works fallback. The AnkiConnect path is the smooth-path for users who have Anki + the addon installed.

### Concept 3.5 — error handling pattern

Notice `AnkiConnectError` in `anki_connect.py:20`:

```python
class AnkiConnectError(Exception):
    """Raised when AnkiConnect is unreachable or returns an error."""
```

Specific exception type. The route that calls it can catch this and surface a clean error message:

```python
try:
    result = await anki_client.add_cards(...)
except AnkiConnectError as e:
    raise HTTPException(status_code=502, detail=str(e))
```

This is the typed-exception pattern (see best-practice doc 02) applied: instead of catching `httpx.ConnectError` everywhere, wrap it once at the integration boundary.

---

## Putting it together: adding a third LLM provider

Imagine you want to add Gemini support. With today's design (two-provider if-elif):

1. Add `GEMINI_API_KEY` env in `config/settings.py`.
2. Add `"gemini": {...}` to `LLM_CONFIG`.
3. Add `from google.generativeai import GenerativeModel` (or whatever).
4. Add `elif self.provider == "gemini": self.client = ...` in `__init__`.
5. Add `_call_gemini(prompt, system_prompt, **kwargs)`.
6. Add the Gemini branch to `generate_completion`.
7. If Gemini supports PDFs natively (it does), update `supports_native_pdf` to return True for both anthropic and gemini.
8. Add `_call_gemini_with_pdf` because the API shape will be different.
9. Realize you've now copy-pasted four retry blocks once more.

With the Strategy version (post-Elevate refactor):

1. Add `GeminiClient(LLMClient)` class with its own `__init__`, `generate_completion`, `generate_from_pdf`.
2. Register it in the `make_llm_client` factory.
3. Done.

The first version's pain compounds; the second's stays linear. That's the value of the abstraction — but only if you're going to have many providers. If you're staying at two forever, the if-elif version is honestly fine.

### Putting it together: the prompt evolution full loop

1. User uploads PDF, session created with `prompt_version_id = active_generation_prompt.id`.
2. LLM generates cards using that prompt's text.
3. User reviews, rejects 5 cards with reason "answer is too verbose."
4. User finalizes session.
5. `analyze_session_and_generate_suggestion(session_id)` runs as a background task.
6. It pulls all rejected cards' reasons, counts them: `{'too_verbose': 5, 'unclear': 1}`.
7. It calls the LLM with the current prompt, the rejection summary, and 5 example rejected cards.
8. LLM returns a proposed new prompt: "Generate concise question-answer pairs. Answers should be 1-2 sentences max."
9. Suggestion saved as `PromptSuggestion` row pointing at the current `PromptVersion`.
10. User opens `/prompts` page, sees the suggestion.
11. User clicks "Accept." A new `PromptVersion` is created with the suggested text, marked active. The old version is deactivated.
12. Next session uses the new prompt. Cards are noticeably more concise. User rejects fewer. Loop converges.

Skip step 9's persistence and the suggestion only exists in the user's browser — refresh and it's gone. Skip step 11's versioning (just overwriting the old prompt) and there's no rollback.

### Putting it together: choosing CSV vs AnkiConnect at runtime

The frontend's `ReviewPage.tsx` renders both buttons. On click:

1. **"Export to Anki"** → `POST /api/v1/export/{session_id}/anki`. Backend tries `AnkiConnectClient.test_connection()` first; if it fails, returns 503 with "Anki is not running." Frontend shows a toast.
2. **"Download CSV"** → `POST /api/v1/export/{session_id}`. Always works. Frontend opens a save dialog.

The user gets to choose; the failure mode of the AnkiConnect path is graceful. This is the "two paths, primary + fallback" pattern that lets you ship an opinionated default without locking out users who can't or won't install an addon.

---

## Common Mistakes

- **Adding a third provider without first dedup'ing the two existing ones.** You triple the duplication. Do M2 first.
- **Auto-accepting prompt suggestions.** You drift the prompt without a human reviewing each step. Within a few sessions you don't recognize the prompt anymore.
- **Putting AnkiConnect URL hardcoded in code.** Then Docker breaks. Always env-driven.
- **Treating CSV and AnkiConnect as alternatives where you must pick one.** They're complements. CSV is the always-works floor; AnkiConnect is the smooth-path.
- **Catching `httpx.ConnectError` directly in route code instead of wrapping it in `AnkiConnectError` at the module boundary.** Breaks if you swap httpx for requests.
- **Treating capabilities (`supports_native_pdf`) as runtime-only data.** When you need to query "does this provider support PDFs?" without instantiating, you can't. Make it a class attribute.

---

## References

- Anthropic SDK: https://github.com/anthropics/anthropic-sdk-python
- OpenAI SDK: https://github.com/openai/openai-python
- AnkiConnect addon: https://ankiweb.net/shared/info/2055492159
- AnkiConnect API docs: https://foosoft.net/projects/anki-connect/
- Gang of Four Strategy pattern (background): https://en.wikipedia.org/wiki/Strategy_pattern
- LangChain `BaseChatModel` (instructive heavyweight reference): https://python.langchain.com/docs/concepts/chat_models/

Source files:

- `modules/llm_interface.py:27-50` (`__init__` provider dispatch)
- `modules/llm_interface.py:207-214` (`supports_native_pdf`)
- `backend/services/prompt_evolution_service.py:28` (the loop entrypoint)
- `modules/anki_connect.py:24-60` (AnkiConnect client)
- `backend/services/card_service.py` (CSV export)
- `config/settings.py:79` (env-driven AnkiConnect URL)
