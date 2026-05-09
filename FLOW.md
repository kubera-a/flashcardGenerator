# Flow

Request-level timing for flashcardGenerator. Read [ARCHITECTURE.md](./ARCHITECTURE.md) first for the system map; this document drills into *what happens, in what order* for each ingestion path. For the *why* behind specific choices, see [docs/decisions/](./docs/decisions/).

---

## 1. The three ingestion paths

flashcardGenerator accepts two source-document shapes — PDFs and markdown ZIPs with images — and the PDF case splits again based on provider capability. Three concrete code paths result:

```
                                UPLOAD
                             /          \
                         PDF             MARKDOWN-ZIP
                        /    \                 |
                Anthropic   OpenAI         Anthropic only
                    |          |               |
        Path A: native PDF   Path B: text   Path C: markdown + images
        _call_anthropic_     PDFProcessor   _call_anthropic_with_
        with_pdf             + _call_*      images
```

The decision is made in `backend/services/session_service.py` at the top of `process_pdf_and_generate_cards`:

```python
if use_native_pdf and llm.supports_native_pdf():
    _process_with_native_pdf(db, session, llm, selected_pages)
else:
    _process_with_text_extraction(db, session, llm, selected_pages)
```

Markdown sessions take a different entry point entirely (`process_markdown_and_generate_cards`).

---

## 2. Path A: PDF + Anthropic (native PDF)

**Trigger:** `session.llm_provider == 'anthropic'` and `pdf_metadata.use_native_pdf == True` (the default).

**Code path:** `session_service.process_pdf_and_generate_cards` → `_process_with_native_pdf` → `LLMInterface.generate_structured_from_pdf` → `_call_anthropic_with_pdf`.

The PDF is base64-encoded and sent as a `document` content block to Anthropic's Messages API. Optionally, embedded images extracted via `pdf_image_extractor.extract_images_from_pdf` are appended as `image` blocks for visual grounding. See [docs/decisions/0002-native-pdf-default.md](./docs/decisions/0002-native-pdf-default.md) for why this is the default.

```mermaid
sequenceDiagram
    actor User
    participant FE as UploadPage.tsx
    participant API as POST /api/v1/sessions/upload-preview
    participant SS as session_service
    participant ImgEx as pdf_image_extractor
    participant LLM as LLMInterface
    participant ANT as Anthropic API
    participant DB as SQLite

    User->>FE: drops lecture.pdf, picks pages 3-12
    FE->>+API: multipart upload + selected_pages, llm_provider=anthropic
    API->>+DB: INSERT INTO sessions (status='pending')
    DB-->>-API: session_id=47
    API->>FE: thumbnails + page count + session_id=47
    FE->>API: POST /sessions/47/start-generation (use_native_pdf=true)
    API-)SS: BackgroundTasks.add_task(process_pdf_and_generate_cards, 47)
    API-->>-FE: 200 {id:47, status:processing}
    FE->>FE: poll GET /sessions/47/status

    Note over SS,DB: Background task — opens its own SessionLocal()
    SS->>DB: SELECT session WHERE id=47
    SS->>+ImgEx: extract_images_from_pdf(file_path, [3..12])
    ImgEx-->>-SS: list of image bytes + media types
    loop for each batch (10 pages, 1-page overlap)
        SS->>+LLM: generate_structured_from_pdf(pdf_path, prompt, images=...)
        LLM->>LLM: _encode_pdf_to_base64
        LLM->>+ANT: messages.create(content=[document, image*, text])
        ANT-->>-LLM: ```json {"cards": [...]}```
        LLM->>LLM: strip ```json fences, json.loads
        LLM-->>-SS: {"cards": [...]}
        loop for each card
            SS->>DB: INSERT INTO cards (status='pending')
        end
        SS->>DB: UPDATE sessions SET processed_chunks
    end
    SS->>DB: UPDATE sessions SET status='ready'

    FE->>API: GET /sessions/47/status (next poll)
    API->>DB: SELECT — sees status='ready'
    API-->>FE: {status:ready}
    FE->>User: redirect to /review/47
```

What this conveys:

- The HTTP response returns *before* the LLM is called (the `-)` async-task arrow).
- Native PDF batches by page (10 pages with 1-page overlap) for the LLM call, not by chunk-of-characters.
- The frontend learns about completion by polling `/status`, not by a websocket or SSE.
- Embedded image extraction (`pdf_image_extractor`) runs in addition to the native PDF block — Claude sees both the document and the standalone image crops.

---

## 3. Path B: PDF + OpenAI / fallback (text-extracted)

**Trigger:** `session.llm_provider == 'openai'`, OR `pdf_metadata.use_native_pdf == False` was set on the session metadata.

**Code path:** `session_service.process_pdf_and_generate_cards` → `_process_with_text_extraction` → `PDFProcessor.process_pdf` (chunking) → `LLMInterface.generate_structured_output` → `_call_openai` (or `_call_anthropic` if Anthropic was selected with `use_native_pdf=False`).

The PDF is parsed by `pdfminer.six`/PyPDF2 (whichever `PDFProcessor` chooses), broken into ~12,000-character chunks (`CHUNK_SIZE` in `config/settings.py`), and stuffed into the user prompt as text. The provider sees only text — figures, tables, and complex layout are lost.

```mermaid
sequenceDiagram
    actor User
    participant FE as UploadPage.tsx
    participant API as POST /api/v1/sessions/upload-preview
    participant SS as session_service
    participant PP as PDFProcessor
    participant LLM as LLMInterface
    participant OAI as OpenAI API
    participant DB as SQLite

    User->>FE: drops lecture.pdf, llm_provider=openai
    FE->>+API: multipart upload
    API->>+DB: INSERT INTO sessions (status='pending')
    DB-->>-API: session_id=48
    API-->>-FE: thumbnails + session_id=48
    FE->>API: POST /sessions/48/start-generation
    API-)SS: BackgroundTasks.add_task(process_pdf_and_generate_cards, 48)
    API-->>FE: 200 {id:48, status:processing}

    Note over SS,DB: Background task — text extraction branch
    SS->>DB: SELECT session WHERE id=48
    SS->>+PP: process_pdf(file_path)
    PP->>PP: pdfminer.six / PyPDF2 extracts text
    PP->>PP: split into ~12,000 char chunks
    PP-->>-SS: (chunks, metadata)
    SS->>DB: UPDATE sessions SET total_chunks=N
    loop for each chunk
        SS->>+LLM: generate_structured_output(prompt + chunk_text)
        LLM->>+OAI: chat.completions.create
        OAI-->>-LLM: response (string, possibly fenced JSON)
        LLM->>LLM: strip fences, json.loads
        LLM-->>-SS: {"cards": [...]}
        loop for each card
            SS->>DB: INSERT INTO cards (status='pending', chunk_index=i)
        end
        SS->>DB: UPDATE sessions SET processed_chunks=i+1
    end
    SS->>DB: UPDATE sessions SET status='ready', completed_at=now()

    FE->>API: GET /sessions/48/status (poll)
    API-->>FE: {status:ready}
    FE->>User: redirect to /review/48
```

What this conveys:

- Chunking happens before the LLM call, not in the LLM module.
- One LLM call per chunk; per-chunk failures don't kill the session — they're collected in `errors` and the session is only marked `failed` if zero cards were produced.
- `processed_chunks` increments after each chunk's commit, so the polling progress percent is monotonic.

---

## 4. Path C: Markdown ZIP + Anthropic (multimodal)

**Trigger:** `POST /api/v1/sessions/upload-markdown` with a ZIP containing one or more `.md` files plus image files (`.png`, `.jpg`, `.gif`, `.webp`). Only `llm_provider='anthropic'` is accepted; the route rejects OpenAI with HTTP 400.

**Code path:** `session_service.process_markdown_and_generate_cards` → `MarkdownProcessor.parse_markdown` → `chunk_markdown` → `LLMInterface.generate_structured_from_markdown` → `_call_anthropic_with_images`.

The ZIP is unpacked under `data/.processing/extractions/<session_uuid>/`. The markdown text is chunked (so a long document can be processed in pieces), and each chunk's referenced images are encoded to base64 and sent as `image` content blocks. The text content is the markdown plus the user prompt.

```mermaid
sequenceDiagram
    actor User
    participant FE as UploadPage.tsx
    participant API as POST /api/v1/sessions/upload-markdown
    participant SS as session_service
    participant MP as MarkdownProcessor
    participant LLM as LLMInterface
    participant ANT as Anthropic API
    participant DB as SQLite
    participant FS as data/.processing/

    User->>FE: drops chapter3.zip (md + 2 images)
    FE->>+API: multipart upload, llm_provider=anthropic
    API->>FS: extract zip to extractions/<uuid>/
    API->>MP: process_zip(zip_path, extract_dir)
    MP-->>API: doc (markdown text + image refs)
    API->>+DB: INSERT INTO sessions (source_type='markdown', status='pending')
    DB-->>-API: session_id=102
    API-->>-FE: preview + image_count=2 + session_id=102
    FE->>API: POST /sessions/102/start-generation
    API-)SS: BackgroundTasks.add_task(process_markdown_and_generate_cards, 102)
    API-->>FE: 200 {id:102, status:processing}

    Note over SS,DB: Background task — markdown branch
    SS->>DB: SELECT session WHERE id=102
    SS->>+MP: parse_markdown(file_path)
    MP-->>-SS: doc (content + image refs)
    SS->>SS: chunk_markdown(content, images)
    SS->>MP: copy_images_to_storage (.processing/images/)
    loop for each chunk
        SS->>+LLM: generate_structured_from_markdown(content, image_paths)
        LLM->>LLM: _encode_image_to_base64 for each image
        LLM->>+ANT: messages.create(content=[image*, text])
        ANT-->>-LLM: ```json {"cards": [..., "[IMAGE: figure_1.png]"]}```
        LLM-->>-SS: {"cards": [...]}
        loop for each card
            SS->>DB: INSERT INTO cards (status='pending')
            SS->>DB: INSERT INTO card_images (linking card to image)
        end
    end
    SS->>DB: UPDATE sessions SET status='ready'

    FE->>API: GET /sessions/102/status (poll)
    API-->>FE: {status:ready}
    FE->>User: redirect to /review/102
    Note over FE: ReviewPage rewrites [IMAGE: figure_1.png]<br/>to <img src=/api/v1/images/102/figure_1.png>
```

What this conveys:

- **No** PDF document block — only image content blocks plus text.
- Image storage is split: originals stay under `extractions/<uuid>/` for the source view, copies go to `.processing/images/` with deck-tag-prefixed filenames so AnkiConnect can find them.
- Cards reference images by the literal `[IMAGE: filename]` token; the frontend rewrites this to an `<img>` tag pointing at `GET /api/v1/images/{session_id}/{filename}`.
- This path **fails** if `llm_provider != 'anthropic'`, both at the upload route (HTTP 400) and again defensively in the background task. See [docs/decisions/0001-llm-provider-strategy.md](./docs/decisions/0001-llm-provider-strategy.md).

---

## 5. Session lifecycle

The `sessions.status` column moves through these states (defined in `backend/db/models.py SessionStatus`):

```mermaid
stateDiagram-v2
    [*] --> PENDING: upload accepted, awaiting selection
    PENDING --> PROCESSING: start-generation triggered
    PENDING --> [*]: delete
    PROCESSING --> READY: cards generated successfully
    PROCESSING --> FAILED: LLM error / parse failure / no cards generated
    PROCESSING --> READY: legacy single-step upload bypasses PENDING
    READY --> REVIEWING: user opens /review/N
    REVIEWING --> REVIEWING: approve / reject / edit / auto-correct
    REVIEWING --> FINALIZED: user clicks finalize
    READY --> PROCESSING: continue-generation
    FINALIZED --> REVIEWING: user re-opens (cards still editable)
    FAILED --> PROCESSING: start-generation re-triggered
    FINALIZED --> [*]: delete
    FAILED --> [*]: delete
```

A few non-obvious behaviors documented by this diagram:

- `PENDING` is entered only by the two preview routes (`upload-preview`, `upload-markdown`). The legacy single-step `POST /sessions/` jumps straight to `PROCESSING` — the SQLAlchemy column default is `'processing'` for backwards compatibility.
- `FAILED` is **not** terminal; the user can re-trigger `start-generation` from a failed state.
- `FINALIZED` is **not** terminal in the editing sense. Cards in finalized sessions remain editable and re-exportable; finalize's only side effect (besides the status flip) is scheduling prompt-evolution analysis.
- On startup, `recover_stuck_sessions()` (in `backend/main.py`) flips any `PROCESSING` rows from a previous crashed run to `FAILED`, so the user can retry.

---

## 6. Prompt-evolution feedback loop

When the user clicks **Finalize**, two things happen: the session status flips to `FINALIZED`, and a background task is scheduled — `prompt_evolution_service.analyze_session_and_generate_suggestion(session_id, llm_provider)`. That task never updates the active prompt directly; it only writes a `PromptSuggestion` row that the user reviews and approves on `PromptsPage.tsx`. See [docs/decisions/0003-prompt-evolution-rationale.md](./docs/decisions/0003-prompt-evolution-rationale.md) for the design rationale.

```mermaid
sequenceDiagram
    actor User
    participant FE as ReviewPage / PromptsPage
    participant API as backend/api/v1/*
    participant PES as prompt_evolution_service
    participant PS as prompt_service
    participant LLM as LLMInterface
    participant DB as SQLite

    User->>FE: clicks "Finalize"
    FE->>+API: POST /sessions/{id}/finalize
    API->>DB: UPDATE sessions SET status='finalized', completed_at=now()
    API->>DB: update_prompt_metrics(version_id, approved, rejected)
    API-)PES: BackgroundTasks.add_task(analyze_session_and_generate_suggestion, id, provider)
    API-->>-FE: 200 {status:finalized, ...stats}

    Note over PES,DB: Background task — opens its own SessionLocal()
    PES->>DB: SELECT cards WHERE session_id=id
    PES->>PES: split into approved / rejected / edited
    alt no rejections and no edits
        PES->>PES: skip — nothing to learn from
    else rejections or edits exist
        PES->>DB: SELECT card_rejections WHERE card_id IN (...)
        PES->>PES: _analyze_rejection_patterns (Counter by type, group reasons)
        PES->>+PS: get_active_prompt(GENERATION)
        PS-->>-PES: current PromptVersion
        PES->>+LLM: generate_completion(meta-prompt with patterns + examples)
        LLM-->>-PES: {suggested_system_prompt, suggested_user_prompt_template, reasoning}
        PES->>DB: INSERT INTO prompt_suggestions (status='pending')
    end

    Note over User,DB: Asynchronously, the user reviews suggestions
    User->>FE: opens /prompts
    FE->>+API: GET /prompts/suggestions
    API->>DB: SELECT prompt_suggestions WHERE status='pending'
    API-->>-FE: list
    User->>FE: clicks "Approve" on suggestion N
    FE->>+API: POST /prompts/suggestions/N/approve
    API->>DB: BEGIN
    API->>DB: UPDATE old PromptVersion SET is_active=false
    API->>DB: INSERT new PromptVersion (parent_version_id=old, is_active=true)
    API->>DB: UPDATE prompt_suggestions[N] SET status='approved'
    API->>DB: COMMIT
    API-->>-FE: new active PromptVersion

    Note over User,DB: Next session uses the new active prompt
```

What this conveys:

- Finalization is the trigger; suggestion generation happens **once per finalized session**, in the background.
- The user is in the loop. The system never overwrites the active prompt automatically — every change requires a human approve.
- New `PromptVersion` rows form a tree via `parent_version_id`, so the version history shows the lineage of edits.
- Sessions hold a `prompt_version_id` foreign key to the version that was active when they were created — historical sessions remain reproducible against the prompt that generated them.

---

## 7. Cross-references

- [ARCHITECTURE.md](./ARCHITECTURE.md) — system map, directories, services, routes, persistence.
- [docs/decisions/](./docs/decisions/) — ADRs explaining design rationale.
- [learning-docs/01-end-to-end-flow.md](./learning-docs/01-end-to-end-flow.md) — narrative version of the upload-to-export flow.
- [learning-docs/02-two-ingestion-paths.md](./learning-docs/02-two-ingestion-paths.md) — code-level walk through Paths A, B, C.
- [learning-docs/04-mermaid-diagrams.md](./learning-docs/04-mermaid-diagrams.md) — Mermaid syntax cheat sheet for keeping these diagrams up to date.
