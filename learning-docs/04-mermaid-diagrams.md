# 04 — Mermaid Diagrams for Architecture and Flow Docs

M1 of `ROADMAP.md` requires "ARCHITECTURE.md" with at least one Mermaid component diagram and "FLOW.md" with at least one Mermaid sequence diagram. GitHub renders Mermaid natively in `.md` files — no tooling, no build step, no images to commit. Learn enough Mermaid to draw the four diagrams this codebase needs and you're done.

This document teaches you those four diagrams from scratch, with the exact Markdown blocks you can paste into the project.

---

## Why this matters

Diagrams compress what prose can't. The two-ingestion-paths concept doc spent 200 words distinguishing path A from path C. A 10-line sequence diagram conveys the same in 5 seconds. M1's documentation-first approach only pays off if the diagrams are accurate, accessible (i.e., right next to the prose), and updatable (i.e., not images).

The signal you've internalized this: when you change `session_service.process_pdf_and_generate_cards`, your reflex is to update the sequence diagram in `FLOW.md` in the same PR.

---

## How GitHub Mermaid works

A Mermaid diagram is just a fenced code block with the language `mermaid`:

````markdown
```mermaid
sequenceDiagram
    Alice->>Bob: Hello Bob, how are you?
    Bob-->>Alice: I am good thanks!
```
````

GitHub's renderer detects the language and produces an interactive SVG inline. The same `.md` file remains diff-friendly text. No GitLab or GitHub action is required.

There are roughly seven diagram types Mermaid supports; flashcardGenerator only needs three:

1. **`sequenceDiagram`** — request-response timelines (the upload flow, the export flow).
2. **`flowchart`** — boxes and arrows (the module dependency graph).
3. **`stateDiagram-v2`** — finite-state machines (the session lifecycle, the card status enum).

---

## Sequence diagrams (`sequenceDiagram`)

**Use case:** "What happens, in time order, when X happens?"

The skeleton:

```mermaid
sequenceDiagram
    participant A as Alice
    participant B as Bob
    A->>B: synchronous call
    B-->>A: response
    A->>+B: synchronous call (activates B)
    B-->>-A: response (deactivates B)
    Note over A,B: a note spanning both
```

Arrow types:

| Syntax | Meaning |
|--------|---------|
| `->>`  | Solid arrow (synchronous call) |
| `-->>` | Dashed arrow (response/return) |
| `-)`   | Async (fire-and-forget) — useful for `BackgroundTasks` |
| `--)`  | Async return |

The `+` and `-` activate/deactivate lifeline boxes — visually shows when a participant is "busy."

### flashcardGenerator example: PDF upload sequence

This is what `FLOW.md` should contain for path A (PDF + Anthropic native):

```mermaid
sequenceDiagram
    actor User
    participant FE as UploadPage.tsx
    participant API as POST /api/v1/sessions/upload-with-pages
    participant SS as session_service
    participant LLM as LLMInterface
    participant ANT as Anthropic API
    participant DB as SQLite

    User->>FE: drops lecture.pdf, picks pages 3-12
    FE->>+API: multipart upload + selected_pages
    API->>+DB: INSERT INTO sessions (status='processing')
    DB-->>-API: session_id=47
    API-)SS: BackgroundTasks.add_task(process_pdf_and_generate_cards, 47)
    API-->>-FE: 200 {id:47, status:processing}
    FE->>FE: poll GET /sessions/47

    Note over SS,DB: Background task runs in worker thread
    SS->>+DB: SessionLocal() — new connection
    SS->>DB: SELECT session WHERE id=47
    SS->>+LLM: generate_structured_from_pdf(pdf_path, prompt, ...)
    LLM->>LLM: _encode_pdf_to_base64
    LLM->>+ANT: messages.create(content=[document, ...images, text])
    ANT-->>-LLM: ```json {"cards": [...]} ```
    LLM->>LLM: _extract_json_from_response
    LLM-->>-SS: {"cards": [...]}
    loop for each card
        SS->>DB: INSERT INTO cards (status='pending')
    end
    SS->>DB: UPDATE sessions SET status='ready' WHERE id=47
    SS->>-DB: db.close()

    FE->>API: GET /sessions/47 (next poll)
    API->>DB: SELECT — sees status='ready'
    API-->>FE: {status:ready}
    FE->>User: redirect to /review/47
```

What it conveys at a glance:

- The HTTP response returns *before* the LLM is called (the `-)` arrow with the dashed return).
- The background task uses a **separate** DB session (the second `SessionLocal()`).
- The frontend learns about completion by polling, not pushing.

### Sequence diagram tips

- Keep participant labels short — they show across the top.
- Use `Note over A,B: text` to call out invariants ("Background task runs in worker thread") that prose would slow down.
- Don't show every line of code; show every actor crossing.

---

## Flowcharts (`flowchart`)

**Use case:** "What depends on what?" or "What are the alternative paths?"

```mermaid
flowchart LR
    A[Box] --> B(Rounded box)
    B --> C{Decision}
    C -->|Yes| D[End]
    C -->|No| E[Other]
    D & E --> F[(Database)]
```

Direction: `LR` (left-right), `TB` (top-bottom), `RL`, `BT`.

Node shapes:

| Syntax | Shape |
|--------|-------|
| `A[text]` | Rectangle |
| `A(text)` | Rounded rectangle |
| `A{text}` | Diamond (decision) |
| `A((text))` | Circle |
| `A[(text)]` | Cylinder (database) |
| `A>text]` | Asymmetric (flag/note) |

Edge labels go in `|...|` between the arrow and the target.

### flashcardGenerator example: module dependency / two ingestion paths

```mermaid
flowchart TD
    Upload[POST /sessions/*] --> Decide{source_type?}
    Decide -->|pdf| PDFCheck{provider == anthropic AND use_native_pdf?}
    Decide -->|markdown| MDCheck{provider == anthropic?}

    PDFCheck -->|yes| PathA[Path A: native PDF]
    PDFCheck -->|no| PathB[Path B: text extracted]
    MDCheck -->|yes| PathC[Path C: markdown + images]
    MDCheck -->|no| Fail[ValueError]

    PathA --> AnthPDF[_call_anthropic_with_pdf]
    PathB --> Extract[PDFProcessor.process_pdf]
    Extract --> Completion[_call_openai or _call_anthropic]
    PathC --> AnthImg[_call_anthropic_with_images]

    AnthPDF & Completion & AnthImg --> Cards[(cards table)]
```

What it conveys at a glance:

- Three terminal LLM call paths (the three boxes feeding into the cards table).
- One unreachable failure mode (markdown + non-anthropic).
- The decision tree from Section "Putting it together" of the two-paths concept doc, rendered visually.

---

## State diagrams (`stateDiagram-v2`)

**Use case:** "How does this entity move through statuses?"

```mermaid
stateDiagram-v2
    [*] --> A
    A --> B: trigger
    B --> A: rollback
    B --> [*]
```

`[*]` is the initial/terminal pseudo-state.

### flashcardGenerator example: session lifecycle

```mermaid
stateDiagram-v2
    [*] --> processing: upload received
    processing --> ready: cards generated successfully
    processing --> failed: LLM error / rate limit / parse failure
    ready --> reviewing: user opens /review/N
    reviewing --> reviewing: approve / reject / edit / auto-correct
    reviewing --> finalized: user clicks finalize
    finalized --> reviewing: user re-opens (still editable)
    finalized --> [*]: export → done
```

This documents two non-obvious behaviors:

- `failed` is terminal — no recovery flow exists today (a future M would add re-process from `failed`).
- `finalized` is **not** terminal in the sense of "no more edits." Cards in finalized sessions remain editable; the only thing finalize does is trigger prompt evolution analysis.

### flashcardGenerator example: card status

```mermaid
stateDiagram-v2
    [*] --> pending: card generated
    pending --> approved: user approve
    pending --> rejected: user reject
    pending --> edited: user edit
    approved --> rejected: user changes mind
    approved --> edited: user changes mind
    rejected --> approved: user changes mind
    rejected --> edited: user changes mind
    edited --> approved: user re-approves edit
    edited --> rejected: user rejects own edit
```

Looks busy because of the "user changes mind" loops, but that *is* the design: every transition is reversible, hence ten labeled edges instead of three.

---

## Putting it together: a documentation-first M1

The acceptance criteria for M1 say "FLOW.md documents PDF-native, PDF-text-extracted, and markdown-ZIP paths with sequence diagrams." Here's the recipe:

1. **One sequence diagram per path** in `FLOW.md`. Path A from above; copy-modify for B (PDFProcessor instead of `_call_anthropic_with_pdf`) and C (markdown_processor + `_call_anthropic_with_images`).
2. **One state diagram for sessions, one for cards** in `FLOW.md` near the top.
3. **One flowchart in `ARCHITECTURE.md`** at the module-dependency level (similar to the second example above, but with module names instead of method names).
4. **Cross-link** between `ARCHITECTURE.md` and `FLOW.md` so the reader knows "click here for the request-level view, click there for the system-level view."

Skip step 1 and your prose has to explain timing in English — gets verbose, gets wrong. Skip step 4 and a contributor reads only one of the docs and forms a half-mental-model.

### Verification

After writing, view the diagram by:

- Opening the file on github.com — the renderer is the canonical preview.
- Or using the VS Code "Markdown Preview Mermaid Support" extension locally.

If the diagram doesn't render, the most common issue is a missing newline between the closing ``` and the next paragraph, or an unsupported character in a label (e.g., parentheses in a node name without quoting).

---

## Common Mistakes

- **Forgetting `mermaid` in the fence**: ```` ``` ```` alone won't render. It must be ```` ```mermaid ````.
- **Using `participant` and a name with spaces**: write `participant SS as session_service` (the `as` is needed when the label has spaces or special characters).
- **Putting unescaped `(` or `)` in a flowchart node label**: wrap in quotes — `A["my (label)"] --> B`.
- **Drawing 30-actor sequence diagrams**: if it's that complex, you're documenting the wrong abstraction level. Drop to a flowchart, then have one sequence per "interesting" path.
- **Letting the diagram drift from the code**: a wrong diagram is worse than no diagram. Treat it like code — review it on every PR that touches the documented code path.

---

## References

- Mermaid sequence diagram: https://mermaid.js.org/syntax/sequenceDiagram.html
- Mermaid flowchart: https://mermaid.js.org/syntax/flowchart.html
- Mermaid state diagrams: https://mermaid.js.org/syntax/stateDiagram.html
- GitHub Mermaid docs: https://docs.github.com/en/get-started/writing-on-github/working-with-advanced-formatting/creating-diagrams
- Mermaid live editor (paste-and-preview): https://mermaid.live/
