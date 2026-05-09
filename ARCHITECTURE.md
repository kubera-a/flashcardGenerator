# Architecture

A top-down map of the flashcardGenerator codebase. Read this before refactoring or adding features. For request-level timing, see [FLOW.md](./FLOW.md). For *why* each major design choice exists, see [docs/decisions/](./docs/decisions/).

This document is descriptive of the current state at commit `eb6caab`. When code drifts from the diagrams, update both the code and the diagram in the same change.

---

## 1. System context

flashcardGenerator turns source documents (PDFs or markdown ZIPs with images) into reviewed Anki flashcards by orchestrating an LLM, a SQLite database, a filesystem store, and a running Anki desktop instance.

```
[ User ] ──drops PDF / ZIP──▶ [ flashcardGenerator ] ──▶ [ OpenAI API ]
                                       │                  [ Anthropic API ]
                                       │                  [ AnkiConnect (localhost:8765) ]
                                       │
                                       ▼
                          [ data/flashcards.db ]
                          [ data/.processing/ ]
                          [ data/exports/ ]
```

External services hit by the system:

- **OpenAI Chat Completions API** — text-extracted PDF path.
- **Anthropic Messages API** — native PDF path and markdown-with-images path; uses document and image content blocks.
- **AnkiConnect** — HTTP API exposed by the AnkiConnect Anki addon at `http://localhost:8765` (or `http://host.docker.internal:8765` in Docker). Used to push decks, media, and notes directly into the user's running Anki without an import dialog.

---

## 2. Container view

The deployable units of the system:

| Container | Tech | Default port | Source |
|-----------|------|--------------|--------|
| Web UI | React 19 + TypeScript + Vite | 5173 (dev) / 3000 (Docker via nginx) | `frontend/` |
| HTTP API | FastAPI on Uvicorn | 8000 | `backend/main.py` |
| Database | SQLite (WAL journal) | (file) `data/flashcards.db` | `backend/db/database.py` |
| File store | Local filesystem | (filesystem) `data/.processing/`, `data/exports/`, `data/input/` | `config/settings.py` |
| Anki integration | AnkiConnect HTTP client | calls `localhost:8765` | `modules/anki_connect.py` |

The HTTP API runs LLM work in `BackgroundTasks`; there is no separate worker process or queue. SQLite WAL mode (set on every startup at `backend/db/database.py`) keeps reader queries non-blocking while the background task writes cards.

There are also two non-server entry points:

- **CLI** (`cli.py` at repo root) — bypasses the HTTP layer and runs `utils/pipeline.Pipeline` directly. Used for `generate` (one-shot PDF → CSV) and `check-api` (smoke test API keys).
- **Sync script** (`scripts/sync_to_anki.sh`) — copies images out of an export directory into Anki's `collection.media` directory and renames the directory under `synced/`. Used in the manual export flow as an alternative to AnkiConnect.

---

## 3. Component view

```mermaid
flowchart LR
    subgraph Frontend["frontend/ (React 19 + TS + Vite)"]
        UI[UploadPage / ReviewPage / PromptsPage / HomePage]
        Client[api/client.ts axios + TanStack Query]
        UI --> Client
    end

    subgraph Backend["backend/"]
        Routes[api/v1/*.py]
        Services[services/*.py]
        DB[(db/database.py + models.py)]
        Routes --> Services
        Services --> DB
    end

    subgraph Modules["modules/ (pure processing)"]
        LLM[llm_interface.py]
        PDFProc[pdf_processor.py]
        MDProc[markdown_processor.py]
        ImgExtr[pdf_image_extractor.py]
        AnkiInt[anki_integration.py]
        AnkiC[anki_connect.py]
        CardGen[card_generation.py]
    end

    subgraph External
        OAI[OpenAI API]
        ANT[Anthropic API]
        ANKI[AnkiConnect :8765]
    end

    Client -->|HTTP| Routes
    Services --> LLM
    Services --> PDFProc
    Services --> MDProc
    Services --> ImgExtr
    Services --> AnkiInt
    Services --> AnkiC
    LLM --> OAI
    LLM --> ANT
    AnkiC --> ANKI

    CLI[cli.py] -->|imports| Pipeline[utils/pipeline.py]
    Pipeline --> LLM
    Pipeline --> PDFProc
    Pipeline --> CardGen
```

What this conveys at a glance:

- The frontend only talks to the routes; it never reaches into services.
- Services orchestrate; modules do the I/O against external APIs and the filesystem.
- The CLI bypasses `backend/` entirely — it has its own pipeline in `utils/`.
- Three external services. Three internal layers (routes / services / modules).

---

## 4. Top-level directories

### `backend/`
The FastAPI application: HTTP layer, services, ORM. `backend/main.py` builds the FastAPI app and registers a lifespan handler that runs `init_db()`, `seed_initial_prompts()`, and `recover_stuck_sessions()` once at startup. `backend/api/v1/` holds the route modules; `backend/services/` holds the orchestration logic; `backend/db/` holds SQLAlchemy models, schemas, the engine, and the `get_db` dependency. Nothing under `backend/` is imported by `modules/`; the dependency direction is one-way.

### `frontend/`
The React 19 + TypeScript single-page app, scaffolded with Vite. `src/pages/` holds the four page components (`HomePage`, `UploadPage`, `ReviewPage`, `PromptsPage`); `src/pages/review/` and `src/pages/upload/` hold the page-specific sub-components carved out in M7; `src/components/` holds shared widgets (`ErrorBanner`, `ErrorBoundary`); `src/api/client.ts` centralizes axios calls and TanStack Query hooks; `src/types/` holds shared TypeScript types mirroring the FastAPI response models. In Docker the build is served by the nginx container defined in `frontend/Dockerfile` + `frontend/nginx.conf`; in development `npm run dev` runs Vite on port 5173.

#### Frontend error handling

Every page surfaces failed mutations through a single inline `<ErrorBanner>` component (`frontend/src/components/ErrorBanner.tsx`) — a styled `<div role="alert">` with `error`, `success`, and `info` variants and an optional dismiss handler. Each page owns one `flash` state slot and writes to it from mutation `onError` / `onSuccess` callbacks; this replaced the previous mix of `alert()` and silent `catch` blocks so every failure path is now visible without leaving the page. A toast library (e.g. `react-hot-toast`) was deliberately not adopted: a styled `<div>` covers current needs without adding a dependency, and a future swap to a toast lib only has to touch the `ErrorBanner` callsites. Beyond per-mutation errors, an `ErrorBoundary` class component in `src/components/ErrorBoundary.tsx` wraps `<App />` at the root in `src/main.tsx` and catches render-time exceptions, showing a fallback panel with a "Reload page" button — the React 19 recommended pattern for top-level boundaries.

### `modules/`
Pure processing code. Each file in this directory talks to an external SDK or the filesystem and never touches the SQLAlchemy session, FastAPI's request context, or anything from `backend/`. `llm_interface.py` is the dual-provider LLM client (see [docs/decisions/0001-llm-provider-strategy.md](./docs/decisions/0001-llm-provider-strategy.md)); `pdf_processor.py` chunks PDFs by character count using PyPDF2/pdfminer.six; `markdown_processor.py` unpacks markdown ZIPs and resolves image references; `pdf_image_extractor.py` pulls embedded images via PyMuPDF; `anki_integration.py` formats cards as Anki-flavored CSV; `anki_connect.py` wraps the AnkiConnect HTTP API; `card_generation.py` is the legacy CLI-side card builder.

### `config/`
Settings and prompt templates. `settings.py` reads environment variables, defines the `data/` subdirectories (creating them on import), and defines `LLM_CONFIG` (model + temperature + max-tokens per provider) and `LOGGING_CONFIG`. `prompts.py` holds the named prompt structures (`GENERATION_PROMPT`, `PDF_GENERATION_PROMPT`, `MARKDOWN_GENERATION_PROMPT`, `CONTINUE_GENERATION_PROMPT`, `BATCH_CONTEXT_TEMPLATE`) used by services. Prompts in `config/prompts.py` are the *seed* prompts; once `seed_initial_prompts()` runs, the active prompt lives in the `prompt_versions` table and may diverge from the seed.

### `data/`
Runtime state. Not committed (the directory exists but contents are gitignored). Subdirectories are created by `config/settings.py` on import:

- `data/flashcards.db` — SQLite database file.
- `data/input/` — user-facing drop directory for the CLI.
- `data/exports/` — user-facing output directory for CSV exports and image bundles.
- `data/.processing/uploads/` — temporary storage for uploaded PDFs and ZIPs.
- `data/.processing/extractions/` — unpacked markdown ZIPs (one subdirectory per session UUID).
- `data/.processing/images/` — stored card images, one filename per image with a deck-tag prefix so AnkiConnect can find them.

### `tests/`
Currently a single file: `test_modules.py`. M5 of the [ROADMAP](./ROADMAP.md) expands this into a real test suite (pytest fixtures, mocked SDK clients, route tests via TestClient). Treat the current file as a smoke-test placeholder.

### `utils/`
Holds `pipeline.py`, the synchronous CLI pipeline. `Pipeline.run(pdf_path, output_path)` chains `PDFProcessor → LLMInterface.generate_completion → AnkiExporter`. This path predates the FastAPI backend and shares no orchestration code with `backend/services/session_service.py` — duplication that ROADMAP M4 calls out for consolidation.

### `scripts/`
A single shell script: `sync_to_anki.sh`. Walks `data/exports/` for unsynced subdirectories, copies their images into Anki's `collection.media`, and renames the directory under `synced/` so the next run skips it. Used as the manual companion to AnkiConnect for users who'd rather not run AnkiConnect.

### `docs/`
Reserved for project documentation. Currently holds `docs/decisions/` (the four ADRs); will grow as later milestones add architecture documents.

### `learning-docs/`
Concept primers and best practices tied to specific ROADMAP milestones. Each numbered file (`01-end-to-end-flow.md`, `02-two-ingestion-paths.md`, `03-llm-interface-duplication-bug.md`, `04-mermaid-diagrams.md`, `05-tenacity-bounded-retry.md`, `06-pytest-fixtures-sdk-mocking.md`, `07-vitest-react-testing-library.md`, `08-fastapi-lifespan-sqlalchemy-di.md`, `09-llm-provider-abstraction-prompt-evolution-anki-export.md`) teaches a concept the upcoming milestone depends on. `learning-docs/best-practices/` holds reusable patterns (e.g., FastAPI lifespan, SQLAlchemy session lifetimes). New contributors should skim `01` and `02` before touching the codebase.

---

## 5. Backend services

All services live under `backend/services/` and follow the convention of taking an explicit `db: Session` parameter from the route, except for background-task functions which open their own `SessionLocal()` and ignore any passed-in `db`.

### `session_service`
File: `backend/services/session_service.py` (currently 867 lines).
The orchestrator. Houses `create_session`, `process_pdf_and_generate_cards` (PDF background task), `process_markdown_and_generate_cards` (markdown background task), `continue_generation`, `finalize_session`, `get_session_stats`, plus the private `_process_with_native_pdf` and `_process_with_text_extraction` branches that decide which LLM call to make. It also owns `chunk_markdown` and `create_page_batches` for splitting large inputs.

The two background-task entry points (`process_pdf_and_generate_cards`, `process_markdown_and_generate_cards`) each open their own `SessionLocal()` because the request DB session is closed by the time `BackgroundTasks` runs them — see [learning-docs/08-fastapi-lifespan-sqlalchemy-di.md](./learning-docs/08-fastapi-lifespan-sqlalchemy-di.md).

### `pdf_service`
File: `backend/services/pdf_service.py`.
Pre-processing helpers used by upload routes: `get_pdf_info` (page count, title, author, outline-derived chapters), `generate_page_thumbnails` (PIL-encoded base64 thumbnails for the upload UI), `extract_chapters` and `_flatten_outline` (PDF outline → flat chapter list), `get_pages_for_chapters` (chapter-index → page-index expansion), `extract_pages` and `encode_pdf_pages_to_base64` (subset-PDF builder for selective native-PDF calls).

### `card_service`
File: `backend/services/card_service.py`.
Per-card CRUD: `get_cards_for_session`, `get_card`, `approve_card`, `reject_card`, `edit_card`, `auto_correct_card` (sends rejection feedback to the LLM and writes back the corrected card), plus `batch_approve_cards` and `batch_reject_cards` for bulk actions.

### `prompt_service`
File: `backend/services/prompt_service.py`.
Manages the `prompt_versions` table. `seed_initial_prompts` runs at startup and inserts a `GENERATION` and `VALIDATION` row from `config/prompts.py` if none exist. `get_active_prompt(prompt_type)` returns the currently active row; `get_active_prompts` returns both. `update_prompt_metrics` updates the per-version `total_cards_generated`, `approved_cards`, `rejected_cards`, and `approval_rate` fields.

### `prompt_evolution_service`
File: `backend/services/prompt_evolution_service.py`.
Implements the prompt-evolution feedback loop. `analyze_session_and_generate_suggestion(session_id, llm_provider)` runs as a background task at session finalization: it pulls all rejected and edited cards, calls `_analyze_rejection_patterns` to count rejection types and group reasons, calls `_generate_prompt_improvement` to ask the LLM for a revised prompt, and writes a `PromptSuggestion` row with status `pending`. The user reviews suggestions on `PromptsPage.tsx`; `approve_suggestion` promotes the suggestion to a new `PromptVersion` row and flips `is_active`, while `reject_suggestion` marks the suggestion rejected without changing the active prompt. See [docs/decisions/0003-prompt-evolution-rationale.md](./docs/decisions/0003-prompt-evolution-rationale.md).

---

## 6. API routes

All routes are mounted under `/api/v1/`; the prefix is added by `app.include_router(api_router, prefix="/api/v1")` in `backend/main.py`. `backend/api/v1/router.py` aggregates the per-resource routers below.

### `backend/api/v1/sessions.py`
Session lifecycle (upload, generation, listing, finalization, deletion):
- `POST /sessions/` — legacy single-step PDF upload (still used by the early CLI flow).
- `POST /sessions/upload-preview` — upload a PDF and get page thumbnails + chapter outline; session enters `pending`.
- `POST /sessions/upload-markdown` — upload a markdown ZIP and get a content preview; session enters `pending`.
- `POST /sessions/{id}/start-generation` — start the LLM background task for a `pending` session, optionally with selected pages or chapters and the `use_native_pdf` flag.
- `POST /sessions/{id}/continue-generation` — kick off another LLM pass on a `ready` session, with optional focus areas.
- `GET /sessions/{id}/thumbnails` — fetch thumbnails for an existing session's PDF.
- `GET /sessions/` — list all sessions with stats.
- `GET /sessions/{id}` — single session with stats.
- `PATCH /sessions/{id}/rename` — set `display_name`.
- `GET /sessions/{id}/status` — progress counters for polling.
- `POST /sessions/{id}/finalize` — flip status to `finalized` and schedule prompt-evolution analysis.
- `DELETE /sessions/{id}` — cascade-delete the session, its files, and its extraction directory.

### `backend/api/v1/cards.py`
Per-card review actions:
- `GET /cards/session/{session_id}` — list cards for a session.
- `GET /cards/{id}` — card detail including rejections.
- `PATCH /cards/{id}/approve`, `/reject`, `/edit` — change card status.
- `POST /cards/{id}/auto-correct` — LLM rewrite based on the rejection reason.
- `POST /cards/batch/approve`, `/batch/reject` — bulk actions.

### `backend/api/v1/export.py`
Export to CSV, with-media bundle, or AnkiConnect:
- `POST /export/session/{id}` — generate the basic CSV.
- `GET /export/download/{filename}` — stream a previously generated file.
- `GET /export/list` — list export files on disk.
- `POST /export/session/{id}/with-media` — generate a CSV plus an image directory under `data/exports/`.
- `GET /export/anki-connect/status` — probe AnkiConnect availability and list decks.
- `POST /export/session/{id}/anki-connect` — push the deck, media, and notes to Anki via AnkiConnect.

### `backend/api/v1/images.py`
Image serving:
- `GET /images/{session_id}/{filename}` — serve a stored card image (used by `<img src=...>` rewrites in the review UI).
- `GET /images/{session_id}/original/{filename:path}` — serve the original ZIP-resident image (used in the markdown source path).

### `backend/api/v1/prompts.py`
Prompt versions and suggestions:
- `GET /prompts/current` — currently active generation + validation prompts.
- `GET /prompts/history` — full version history.
- `GET /prompts/suggestions`, `/suggestions/{id}` — pending suggestions.
- `POST /prompts/suggestions/{id}/approve` — promote a suggestion to a new active version.
- `POST /prompts/suggestions/{id}/reject` — mark suggestion rejected.
- `GET /prompts/analytics` — approval rates by version.

---

## 7. Persistence boundaries

### SQLite tables (`data/flashcards.db`)

Defined in `backend/db/models.py`:

- **`sessions`** — one row per upload. Columns: `id`, `filename`, `display_name`, `file_path`, `source_type` (`pdf` | `markdown`), `pdf_metadata` (JSON blob — selected pages, batch strategy, error messages), `status`, `total_chunks`, `processed_chunks`, `llm_provider`, `created_at`, `completed_at`, `prompt_version_id`. Cascades to `cards` on delete.
- **`cards`** — one row per generated flashcard. Columns: `id`, `session_id`, `front`, `back`, `tags` (JSON list), `status`, `original_front`, `original_back` (preserved when the user edits), `chunk_index`, `created_at`, `reviewed_at`. Cascades to `card_rejections` and `card_images` on delete.
- **`card_images`** — one row per image referenced by a card. Columns: `id`, `card_id`, `session_id`, `original_filename`, `stored_filename`, `media_type`, `file_size`, `created_at`.
- **`card_rejections`** — one row per rejection event (a card can be rejected, un-rejected, and re-rejected; each gets a new row). Columns: `id`, `card_id`, `reason`, `rejection_type` (`unclear` | `incorrect` | `irrelevant` | `formatting`), `auto_corrected`, `created_at`.
- **`prompt_versions`** — one row per stored prompt. Columns: `id`, `prompt_type` (`generation` | `validation`), `system_prompt`, `user_prompt_template`, `version`, `is_active`, `parent_version_id`, plus aggregate counters (`total_cards_generated`, `approved_cards`, `rejected_cards`, `approval_rate`).
- **`prompt_suggestions`** — one row per LLM-generated proposal for an improved prompt. Columns: `id`, `prompt_version_id`, `session_id`, `suggested_system_prompt`, `suggested_user_prompt_template`, `reasoning`, `rejection_patterns` (JSON), `status` (`pending` | `approved` | `rejected`).

### Filesystem layout (paths from `config/settings.py`)

```
data/
├── flashcards.db                # SQLite, WAL mode
├── input/                       # user-facing CLI drop directory
├── exports/                     # generated CSV + image bundles
└── .processing/                 # internal, hidden
    ├── uploads/                 # raw uploaded PDFs and ZIPs
    ├── extractions/<uuid>/      # unpacked markdown ZIPs, one dir per session
    └── images/                  # stored card images (deck-tag prefixed)
```

The `data/.processing/` prefix marks these as implementation details of the running server; the leading dot keeps them visually distinct from the user-facing `input/` and `exports/` directories. `delete_session` cleans up these paths.

---

## 8. Ingress points

The system has three ingress points (places where work originates) and one egress point that's externally addressable (AnkiConnect, going *out* of the system to Anki).

### CLI (`cli.py`)
A `click`-based two-command CLI: `generate` (synchronous PDF → CSV via `utils/pipeline.Pipeline`) and `check-api` (smoke-test the LLM provider's API key by issuing a trivial completion). Loads `LOGGING_CONFIG` from `config/settings.py` at module import. Does not touch the database; does not use the FastAPI app. Useful for quick scripted runs and for smoke-testing API credentials without spinning up the server.

### Web UI (FastAPI + Vite frontend)
The dominant ingress path. The Vite dev server runs on `http://localhost:5173` (or `:3000` in Docker via nginx); the FastAPI backend runs on `http://localhost:8000`. CORS is permissive for the Vite/Docker origins (configured in `backend/main.py`). The frontend uses axios + TanStack Query to talk to the backend; uploads use multipart, polling is via `GET /sessions/{id}/status`. See [FLOW.md](./FLOW.md) for the upload-to-export sequence.

### AnkiConnect (outbound)
Not strictly an ingress — flashcardGenerator initiates the call. Hits the AnkiConnect Anki addon (https://ankiweb.net/shared/info/2055492159) at `localhost:8765`, pushing decks, media files, and notes directly into the user's running Anki. In Docker this is rewritten to `host.docker.internal:8765` so the containerized backend can reach the host's Anki. This is the alternative to the manual "import CSV in Anki" flow; the CSV path remains supported for users who don't run AnkiConnect.

---

## 9. Module boundaries

**The rule (formalised in M4):**

- `modules/` = **pure processing.** Each file talks to an external SDK or the filesystem. It never imports `fastapi`, `backend.*`, or any SQLAlchemy session. A `modules/` function returns a value; it does not write to the database.
- `backend/` = **HTTP, persistence, orchestration.** `backend/api/v1/` owns request/response shapes; `backend/services/` orchestrates work and owns the SQLAlchemy session lifetime; `backend/db/` owns the engine and ORM models. `backend/` may import `modules/` freely.
- The dependency direction is one-way: nothing under `backend/` is imported by `modules/`.
- The frontend talks to `backend/api/v1/` only — never services, never modules.
- The CLI (`cli.py`, post-M4 the only CLI surface) shares `modules/` and `utils/pipeline.py` but does not touch `backend/`.

```
frontend/  →  backend/api/v1/   →  backend/services/   →  modules/
                                          │
                                          ▼
                                   backend/db/  (ORM)
```

### Audit (M4)

Three greps over `modules/`, all expected to return zero hits:

```bash
$ grep -rn "from fastapi\|import fastapi" modules/ --include='*.py'
# (zero hits)

$ grep -rn "from backend\.\|import backend\." modules/ --include='*.py'
# (zero hits)

$ grep -rn "from sqlalchemy\|import sqlalchemy" modules/ --include='*.py'
# (zero hits)
```

As of M4, all three greps return zero hits — the boundary holds. M4 documents the rule but does not introduce automated enforcement; that remains future work.

### Common violation pattern to watch for

A module file that imports `from backend.db.models import ...` to "save the result directly." Whenever you see that, the right fix is to make the module return a value and have the caller (a service) write to the DB. The same pattern would apply to a `modules/` file calling `from fastapi import HTTPException` to "raise a typed HTTP error" — the right fix is to raise a domain exception and let the service translate it.

### Future work (Elevate, not in M4)

The ROADMAP M4 entry mentions formalising this rule with an automated check — either an [`import-linter`](https://import-linter.readthedocs.io/) config (declarative `[tool.importlinter.contracts]` blocks) or a pytest that walks the AST of `modules/` and rejects `backend.*`/`fastapi`/`sqlalchemy` imports. M4 lands the rule and the audit; automated enforcement is deferred. Trigger to upgrade: a future contributor accidentally introduces a violation that review misses.

---

## 10. Cross-references

- [FLOW.md](./FLOW.md) — request-level sequences for the three ingestion paths, the session lifecycle, and the prompt-evolution feedback loop.
- [ROADMAP.md](./ROADMAP.md) — milestone-by-milestone improvement plan.
- [docs/decisions/](./docs/decisions/) — ADRs explaining why each major design choice exists.
- [learning-docs/](./learning-docs/) — concept primers for contributors. Start with `01-end-to-end-flow.md` and `02-two-ingestion-paths.md`.
