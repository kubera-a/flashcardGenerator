# 01 — The End-to-End Flow

This document is the foundational mental model for the flashcardGenerator. Everything else in the codebase is easier to understand once you can trace, in order, what happens from "user drags a PDF" to "Anki CSV is downloaded."

If you can't draw the call graph from memory after reading this, you should not be touching `session_service.py` or `llm_interface.py` — you'll move code around and break invariants you didn't know existed.

---

## Why this matters

Every later refactor in `ROADMAP.md` (M2 dedupe, M3 config centralization, M4 CLI consolidation, M5 testing) depends on knowing **what runs where**. If you think `pdf_service.process_pdf_async` is the function that calls Claude, you'll write a useless test. If you think Mermaid diagrams in `FLOW.md` are decorative, you'll never get round to keeping them in sync, and the next contributor will rebuild a wrong mental model from stale docs.

The signal you've internalized this: someone says "the cards aren't appearing in the review UI" and you can name the four files you'd grep first, in priority order.

---

## The actors

There are five things participating in any single PDF-to-Anki round trip:

| Actor | Lives in | Responsibility |
|-------|----------|----------------|
| **Frontend (React)** | `frontend/src/pages/UploadPage.tsx`, `ReviewPage.tsx` | Drag-and-drop, page selection, review UI |
| **Backend API layer** | `backend/api/v1/sessions.py`, `cards.py`, `export.py`, `images.py`, `prompts.py` | Validates HTTP shape, pulls a DB session, calls a service function |
| **Backend services** | `backend/services/session_service.py` (867 lines), `card_service.py`, `pdf_service.py`, `prompt_evolution_service.py`, `prompt_service.py` | Orchestration; persistence; business rules |
| **Modules (pure processing)** | `modules/llm_interface.py`, `pdf_processor.py`, `markdown_processor.py`, `pdf_image_extractor.py`, `card_generation.py`, `anki_integration.py`, `anki_connect.py` | Talk to LLM SDKs and to the filesystem; no DB, no FastAPI |
| **Database (SQLite via SQLAlchemy)** | `backend/db/database.py`, `models.py`, file at `data/flashcards.db` | Sessions, cards, prompts, rejections |

The architectural rule (informal, will be made formal in M4) is: **`modules/` never imports from `backend/`**. `backend/services/` is allowed to import from `modules/`. The frontend only knows about the API, never the services or modules. Violations of this rule are the kind of thing M4 audits.

---

## The full flow, step by step

### Phase 0 — Backend startup

Before any user interaction, FastAPI's lifespan hook runs. Source: `backend/main.py:33-41`.

```python
@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()                       # create tables + run migrations
    seed_initial_prompts()          # ensure a default generation prompt exists in DB
    recover_stuck_sessions()        # any session in PROCESSING from a previous crash → FAILED
    yield
    # Shutdown (nothing to do)
```

This is FastAPI's officially recommended startup/shutdown pattern (the older `@app.on_event("startup")` decorator is deprecated). The `@asynccontextmanager` decorator turns an async generator into a context manager — code before `yield` runs at startup, code after runs at shutdown. The implication: if `init_db()` raises, the app refuses to boot, which is what you want.

`recover_stuck_sessions` exists because if the process dies mid-LLM-call, the session row stays in `PROCESSING` forever; on restart we mark them `FAILED` so the user knows to retry. Without this, a single crash poisons sessions invisibly.

### Phase 1 — Upload

User drops a PDF on `UploadPage.tsx`. The frontend POSTs `multipart/form-data` to one of:

- `POST /api/v1/sessions/` — legacy endpoint (line 57 in `sessions.py`), accepts a single PDF
- `POST /api/v1/sessions/upload-with-pages` — newer; user has already previewed pages and selected a subset
- `POST /api/v1/sessions/upload-markdown-zip` — markdown-with-images path

Each route handler:

1. Validates the file extension.
2. Streams the upload to `data/.processing/uploads/` (paths are centralized in `config/settings.py`).
3. Calls `session_service.create_session(...)` which inserts a row in `sessions` with `status='processing'` and a `prompt_version_id` pointing to the currently active generation prompt.
4. Schedules the heavy work via FastAPI's `BackgroundTasks`:

```python
background_tasks.add_task(process_pdf_and_generate_cards, session.id)
```

5. Returns the session ID **immediately**. The HTTP response does not wait for card generation.

This last step is critical and recurring: **HTTP response → fast; LLM work → in the background, write progress to DB**. The frontend polls.

### Phase 2 — Card generation (background task)

`session_service.process_pdf_and_generate_cards` (line 72 in `session_service.py`) is the centerpiece. It opens its **own** DB session — it does not reuse the one from the request handler — because the request's DB session is closed as soon as the HTTP response is returned.

```python
def process_pdf_and_generate_cards(session_id: int, db: Session | None = None) -> None:
    db = SessionLocal()  # background tasks own their session
    try:
        session = db.query(DBSession).filter(DBSession.id == session_id).first()
        ...
        llm = LLMInterface(provider=session.llm_provider)
        if use_native_pdf and llm.supports_native_pdf():
            _process_with_native_pdf(db, session, llm, selected_pages)
        else:
            _process_with_text_extraction(db, session, llm, selected_pages)
    except Exception as e:
        # mark session FAILED, log
    finally:
        db.close()
```

There are two ingestion paths from here. They diverge at line 100. Both eventually call `LLMInterface.generate_structured_from_pdf(...)` or `generate_structured_from_markdown(...)`, which calls Anthropic or OpenAI, which returns JSON, which we parse into `Card` rows.

The cards are inserted with `status='pending'` and the session is updated to `status='ready'` (or in some flows `status='reviewing'`) so the frontend's poll knows to redirect to the review page.

### Phase 3 — Review

`ReviewPage.tsx` (604 lines — the largest frontend file, scheduled for splitting in M7) loads the session, fetches `GET /api/v1/cards?session_id=X`, and renders each card with approve/reject/edit controls.

User actions hit:

- `PATCH /api/v1/cards/{id}/approve`
- `PATCH /api/v1/cards/{id}/reject` with a body containing `reason` and `type` (`unclear`, `incorrect`, `irrelevant`, `formatting`)
- `PATCH /api/v1/cards/{id}/edit` with the new front/back
- `POST /api/v1/cards/{id}/auto-correct` — sends rejection feedback to the LLM and gets a rewritten card back

The status field on `Card` toggles among `pending`, `approved`, `rejected`, `edited`. Note the user can change their mind: rejected → approved → edited freely.

### Phase 4 — Finalize

Clicking "Finalize" hits `POST /api/v1/sessions/{id}/finalize`. This:

1. Sets the session status to `finalized`.
2. Background-task-schedules `prompt_evolution_service.analyze_session_and_generate_suggestion(session_id)`.

That service collects rejection patterns and asks the LLM to suggest an improved generation prompt. The suggestion is stored in `prompt_suggestions`; the user reviews/applies it on `PromptsPage.tsx`. This is the prompt evolution loop — cards generated from session N+1 use a prompt informed by what users rejected in session N.

### Phase 5 — Export

Two paths:

- **CSV**: `POST /api/v1/export/{session_id}` — `card_service` builds a CSV with `[IMAGE: filename]` references; the frontend opens a save dialog.
- **AnkiConnect**: `POST /api/v1/export/{session_id}/anki` — the backend talks directly to Anki running on the user's machine via `modules/anki_connect.py` (HTTP to `localhost:8765`, the AnkiConnect addon). It creates the deck, stores the media files into Anki's `collection.media`, and adds notes — all without the user touching Anki's import dialog.

In Docker, the AnkiConnect URL is `http://host.docker.internal:8765` (env-driven via `ANKI_CONNECT_URL` in `config/settings.py`).

---

## Putting it together: a single PDF upload, traced

Imagine a user uploads `lecture.pdf` selecting pages 3-12 with provider Anthropic.

1. **Frontend** (`UploadPage.tsx`) → `POST /api/v1/sessions/upload-with-pages`, body has the PDF + `selected_pages=[3,4,5,6,7,8,9,10,11,12]`
2. **Route** (`sessions.py`) saves to `data/.processing/uploads/lecture.pdf`, calls `create_session(filename='lecture.pdf', llm_provider='anthropic', source_type='pdf')`, gets session id 47, schedules background task, returns `{id: 47, status: 'processing'}`
3. **Background task** (`session_service.process_pdf_and_generate_cards(47)`):
   - Opens new `SessionLocal()`
   - Loads session 47, sees `use_native_pdf=True`, calls `_process_with_native_pdf`
   - Extracts images from those pages with `pdf_image_extractor.extract_images_from_pdf(...)`
   - Calls `llm.generate_structured_from_pdf(pdf_path, prompt, output_format, page_indices=[3..12], images=[...])`
4. **LLMInterface** (`llm_interface.py:361`):
   - `supports_native_pdf()` returns True for Anthropic
   - `_call_anthropic_with_pdf(pdf_data_b64, prompt, system_prompt, images=...)`
   - Anthropic returns `{ "cards": [{"front": "...", "back": "..."}, ...] }` as a string with ```json fences
   - JSON-fence-strip, `json.loads`, return dict
5. **Service** inserts each card row, sets `session.status='ready'`, commits, closes the DB session
6. **Frontend**, polling, sees status flip and routes to `/review/47`
7. **ReviewPage.tsx** loads cards, user approves/rejects, finalizes
8. **Finalize** triggers `prompt_evolution_service.analyze_session_and_generate_suggestion(47)`, suggestion appears on PromptsPage
9. **Export** → CSV download or AnkiConnect push, done

Skip step 6's polling design (have the frontend hold an open HTTP request waiting for cards) and you'll cause request timeouts on big PDFs and a much worse failure mode than "ready never came." Skip step 4's JSON-fence-strip and you'll get `JSONDecodeError` on every Claude response that includes ```json (which is almost all of them).

---

## What can go wrong (real bugs, not hypotheticals)

- **Background task starts before the request commits**: not currently a bug because we commit the session row before scheduling the task, but if you ever reorder this, the task will see a missing session.
- **Two upload requests for the same file**: nothing prevents this; both run; you get duplicate cards. The CLI doesn't have this risk because it runs synchronously.
- **Polling holds a DB connection**: the `get_db` dependency in `database.py` opens and closes per request, so this is fine — but a future refactor that switches to a long-lived "watch session" endpoint would need to think about connection lifetime.
- **Lifespan hook fails midway**: if `seed_initial_prompts()` raises, `recover_stuck_sessions()` never runs and zombie sessions linger. Currently the hook has no try/except — a fail-fast posture, intentional.

---

## Common Mistakes

- **Confusing the request DB session with the background task DB session.** They are different objects with different lifetimes. The request one closes when the HTTP response is sent. Background tasks must call `SessionLocal()` themselves.
- **Treating `process_pdf_and_generate_cards` as a service in the FastAPI dependency-injection sense.** It's a plain function scheduled with `BackgroundTasks.add_task`. No DI, no `Depends(...)`.
- **Believing native PDF and OpenAI work together.** They don't — `supports_native_pdf()` returns True only for Anthropic. OpenAI always falls back to text extraction via `PDFProcessor`.
- **Editing `FLOW.md` and forgetting `ARCHITECTURE.md` (when M1 lands).** They are the same document at different zoom levels and must agree.
- **Blocking the upload route on card generation.** If you `await process_pdf_and_generate_cards(...)` instead of using `BackgroundTasks`, every upload of a large PDF causes an HTTP timeout.

---

## References (for further reading; not required)

- FastAPI Lifespan: https://fastapi.tiangolo.com/advanced/events/
- FastAPI BackgroundTasks: https://fastapi.tiangolo.com/tutorial/background-tasks/
- SQLAlchemy session basics: https://docs.sqlalchemy.org/en/20/orm/session_basics.html

Source files referenced in this doc:

- `backend/main.py:33-49` (lifespan)
- `backend/api/v1/sessions.py:57-80` (upload route)
- `backend/services/session_service.py:72-115` (background processing entry)
- `modules/llm_interface.py:361-434` (PDF dispatch)
- `frontend/src/pages/ReviewPage.tsx` (604 lines; review UI)
