# Review: Milestone 1 — Architectural documentation

## Status
**Phase:** complete
**Started:** 2026-05-09 at `eb6caab` (merge-base on `main`)
**Completed:** 2026-05-09
**Run mode:** autonomous (`/phased-plan-auto` initiated by spec, executed manually after the auto-run timed out post-spec-freeze)
**Learning-milestone overlap:** Milestone 1 is itself a learning-tagged milestone — the user invoked `/phased-plan-auto` as the explicit opt-in to autonomous documentation authoring.
**Remote:** `git@github.com:kubera-a/flashcardGenerator.git`

---

## 1. Motivation

The flashcardGenerator codebase has grown organically: a 21KB `LLMInterface`, an 867-line `session_service.py`, two CLI entry points (one dead), three ingestion paths (PDF native, PDF text-extracted, markdown-ZIP-with-images), a feedback loop that mutates prompts based on rejection patterns, and three frontends (CLI, web UI, AnkiConnect). The README explains *features* well, but no document explains how the system is *put together* — which makes safe refactoring impossible. ROADMAP M2–M7 each refactor or test a piece of this system; without an architectural reference, every later milestone has to re-read the codebase to plan, and every refactor risks regressions because the implicit contract between modules is undocumented.

Milestone 1's strategic role (per ROADMAP § Milestones / M1) is therefore to **freeze the architectural intent in living documents before any code changes touch the system**. Three artifacts are produced: (1) `ARCHITECTURE.md` — a top-down map of every directory, every service, every persistence boundary, every ingress point, with at least one Mermaid component diagram. (2) An expanded `FLOW.md` — the existing 6-line markdown→Anki flow grows into three sequence-diagrammed paths plus the session lifecycle and the prompt-evolution feedback loop. (3) A `docs/decisions/` directory with four ADRs that record *why* each major design choice exists, so a future contributor (human or autonomous) can challenge or preserve them on principle rather than rediscovering them by archaeology.

This is a documentation-only milestone. Zero source files are modified. The acceptance criteria in ROADMAP § Milestone 1 are explicit on this point ("No code is changed in this milestone"). The work delivers the written reference that M2–M7 will refactor *against*.

## 2. Goals & non-goals

**Goals:**
- Create `ARCHITECTURE.md` at repo root with: directory map (paragraph per top-level dir), service/route inventory, data flow diagram, persistence boundaries (SQLite tables + filesystem layout), ingress points (CLI, web UI, AnkiConnect), and at least one Mermaid component diagram.
- Replace the current 6-line `FLOW.md` with: PDF-native ingestion path, PDF-text-extraction ingestion path, markdown-ZIP-with-images ingestion path, the session lifecycle (PENDING → PROCESSING → READY → REVIEWING → FINALIZED → FAILED), and the prompt-evolution feedback loop. At least one Mermaid sequence diagram per ingestion path.
- Create `docs/decisions/` with four ADRs (~1 page each):
  - `0001-llm-provider-strategy.md` — Why dual-provider (OpenAI + Anthropic) with provider-specific code paths
  - `0002-native-pdf-default.md` — Why native PDF mode is the default for Anthropic
  - `0003-prompt-evolution-rationale.md` — Why prompts are versioned in the DB and evolved from feedback
  - `0004-frontend-stack.md` — Why React 19 + TypeScript + Vite + TanStack Query + axios
- Update `README.md` with a "Documentation" section linking the four new docs (`ARCHITECTURE.md`, `FLOW.md`, `ROADMAP.md`, `docs/decisions/`).

**Non-goals:**
- No source code is changed (Python, TypeScript, config). This is enforced by the ROADMAP M1 acceptance criterion.
- No new tests are added (M5/M6 territory).
- No refactoring of `LLMInterface`, `session_service.py`, or any module — even where the documentation surfaces obvious smells (M2/M4 territory).
- No frontend or backend dependency changes.
- ADRs document the *current* state and rationale, not aspirational future architecture. Forward-looking suggestions live in ROADMAP "Elevate" entries; ADRs are descriptive, not prescriptive.
- No diagrams beyond Mermaid (no PlantUML, no exported PNGs, no draw.io). GitHub renders Mermaid natively in `.md` — that's the deliverable surface.

## 3. Pre-execution spec  [FROZEN at `eb6caab`]

### Phase 1: ARCHITECTURE.md
**Goal:** Top-down architecture map of every directory, every service, every route, every persistence boundary, every ingress point. At least one Mermaid component diagram.
**Files:** `ARCHITECTURE.md` (new)
**Verify:** File exists, references every top-level directory, contains at least one Mermaid `flowchart` block.
**Status:** complete (2026-05-09)
**Acceptance:**
- [x] `ARCHITECTURE.md` exists at repo root.
- [x] Every top-level directory (`backend/`, `frontend/`, `modules/`, `config/`, `data/`, `tests/`, `utils/`, `scripts/`, `docs/`, `learning-docs/`) gets a one-paragraph description.
- [x] Every backend service (`session_service`, `pdf_service`, `card_service`, `prompt_service`, `prompt_evolution_service`) is named and described.
- [x] Every API route module (`sessions`, `cards`, `export`, `images`, `prompts`) is named and its surface listed.
- [x] Every ingress point (CLI, web UI, AnkiConnect) is named.
- [x] At least one Mermaid `flowchart` component diagram is present (the Component view).
- [x] Persistence boundaries (SQLite schema + filesystem dirs from `config/settings.py`) are explicitly listed.

### Phase 2: FLOW.md (expanded)
**Goal:** Replace 6-line skeleton with three diagrammed ingestion paths, the session lifecycle, and the prompt-evolution feedback loop.
**Files:** `FLOW.md` (rewrite)
**Verify:** File exists, contains exactly three `sequenceDiagram` blocks (one per ingestion path), one lifecycle diagram, one feedback-loop diagram.
**Status:** complete (2026-05-09)
**Acceptance:**
- [x] `FLOW.md` documents PDF-native ingestion path (Anthropic + native PDF API).
- [x] `FLOW.md` documents PDF-text-extracted ingestion path (OpenAI / fallback via `PDFProcessor`).
- [x] `FLOW.md` documents markdown-ZIP-with-images path (Anthropic-only, multimodal).
- [x] At least one Mermaid sequence diagram per ingestion path (3 sequenceDiagrams + 1 stateDiagram-v2 lifecycle + 1 sequenceDiagram for the feedback loop).
- [x] Session lifecycle (state transitions) documented with diagram.
- [x] Prompt-evolution feedback loop documented with diagram.

### Phase 3: ADRs in docs/decisions/
**Goal:** Four lightweight ADRs (~1 page each) capturing key design decisions.
**Files:** `docs/decisions/0001-llm-provider-strategy.md`, `0002-native-pdf-default.md`, `0003-prompt-evolution-rationale.md`, `0004-frontend-stack.md` (all new)
**Verify:** All four files exist, each follows ADR format (Status / Context / Decision / Consequences).
**Status:** complete (2026-05-09)
**Acceptance:**
- [x] `docs/decisions/0001-llm-provider-strategy.md` exists and explains dual-provider rationale.
- [x] `docs/decisions/0002-native-pdf-default.md` exists and explains native PDF default for Anthropic.
- [x] `docs/decisions/0003-prompt-evolution-rationale.md` exists and explains versioned prompts + feedback loop.
- [x] `docs/decisions/0004-frontend-stack.md` exists and explains React 19 + TypeScript + Vite + TanStack Query + axios choice.

### Phase 4: README.md "Documentation" section
**Goal:** Add discoverability section linking the new docs.
**Files:** `README.md` (modified)
**Verify:** `grep -n "## Documentation" README.md` returns a hit; the section links to ARCHITECTURE.md, FLOW.md, ROADMAP.md, and docs/decisions/.
**Status:** complete (2026-05-09)
**Acceptance:**
- [x] `README.md` has a `## Documentation` section.
- [x] The section links to `ARCHITECTURE.md`, `FLOW.md`, `ROADMAP.md`, `docs/decisions/`, and `learning-docs/`.

## 4. Approach & design patterns

| Pattern | Rationale (one line) | Where it lives |
|---|---|---|
| **C4-lite component model** | Top-down (system → containers → components) keeps ARCHITECTURE.md scannable without UML overhead. | `ARCHITECTURE.md` § "Component view" |
| **Sequence-per-path** | Each ingestion path has its own sequence diagram so readers don't conflate them. | `FLOW.md` § PDF-native, § PDF-text, § Markdown |
| **MADR-lite ADR format** | Status / Context / Decision / Consequences — minimal but enough to challenge a decision later. | `docs/decisions/000*.md` |
| **Living-document linking** | README points to the docs; ROADMAP points to the docs; the docs cross-link to each other and to source via `path:line`. Discoverability without duplication. | All four files |

#### Pattern code

**C4-lite component model** — top-down without UML overhead:

```markdown
## System context
[Box: User] → [Box: flashcardGenerator] → [Box: OpenAI / Anthropic / AnkiConnect]

## Container view
flashcardGenerator decomposes into:
- Web UI (React) — port 5173 dev / 3000 docker
- API (FastAPI) — port 8000
- SQLite — file at data/flashcards.db
- File store — data/.processing/{uploads, extractions, images}

## Component view (mermaid flowchart)
```mermaid
flowchart LR
    UI[React UI]
    API[FastAPI]
    SVC[services/]
    MOD[modules/]
    DB[(SQLite)]
    UI --> API --> SVC --> MOD
    SVC --> DB
```
```

The C4 model has four levels (System → Container → Component → Code); only the first three matter for a maintainability-focused doc, and we abbreviate Code to file/function references inline. This avoids UML-class noise while keeping the trail back to source explicit.

**Sequence-per-path** — separate diagrams instead of an "ingestion overview":

```markdown
## PDF-native ingestion
\`\`\`mermaid
sequenceDiagram
    Client->>API: POST /sessions/upload-preview (file, llm_provider=anthropic)
    API->>session_service: create_session
    ...
\`\`\`

## PDF-text-extracted ingestion
\`\`\`mermaid
sequenceDiagram
    Client->>API: POST /sessions/upload-preview (file, llm_provider=openai)
    ...
\`\`\`
```

A single "unified" diagram would have to fork on `if llm.supports_native_pdf()` mid-flow — readers have to mentally execute the conditional. Three diagrams cost more lines but each is linear and self-contained.

**MADR-lite ADR format** — Markdown Any Decision Records:

```markdown
# 0001. LLM provider strategy

**Status:** Accepted

## Context
The system needs to ...

## Decision
We use dual-provider ...

## Consequences
+ Users can A/B compare ...
- Provider quirks leak into `_call_*` methods ...
```

Full MADR has alternatives + references sections; we elide those for the lightweight (~1 page) format the milestone calls for. ROADMAP "Elevate" entries cover alternatives at a higher level.

**Living-document linking** — discoverability without duplication:

```markdown
README.md:
## Documentation
- [ARCHITECTURE.md](./ARCHITECTURE.md) — system overview
- [FLOW.md](./FLOW.md) — sequence diagrams
- [docs/decisions/](./docs/decisions/) — ADRs
- [ROADMAP.md](./ROADMAP.md) — improvement roadmap
```

The README links *out* — it doesn't restate. ARCHITECTURE.md links *back* to source files (`backend/api/v1/sessions.py:57`). ADRs link to ARCHITECTURE/FLOW for context. No content is duplicated, so updates only happen in one place.

## 5. Alternatives considered

#### Documentation format: a single MEGA-doc vs. split files

```markdown
# Rejected — one doc with everything inline
ARCHITECTURE.md (15+ pages):
  ## System
  ## Containers
  ## Components
  ## Sequence: PDF-native
  ## Sequence: PDF-text
  ## Sequence: Markdown
  ## Decision: dual provider
  ## Decision: native PDF
  ## Decision: prompt evolution
  ## Decision: frontend stack

# Chosen — split by purpose
ARCHITECTURE.md (static structure)
FLOW.md (dynamic behavior — sequences)
docs/decisions/000*.md (decision records)
```

ROADMAP § M1 explicitly names three artifacts, mirroring how the C4 model splits structure (ARCHITECTURE) from behavior (FLOW) and decisions (ADRs). A single doc would force readers to scroll past sections they don't need; the split lets a contributor with a refactor question reach for the right doc directly.

#### ADR style: full MADR vs. lightweight prose

```markdown
# Rejected — full MADR template
**Date:** 2026-05-09
**Deciders:** ...
**Consulted:** ...
**Informed:** ...
## Context and Problem Statement
## Decision Drivers
## Considered Options
## Decision Outcome
### Positive Consequences
### Negative Consequences
## Pros and Cons of the Options
### Option 1
### Option 2

# Chosen — MADR-lite (Status / Context / Decision / Consequences)
**Status:** Accepted
## Context
## Decision
## Consequences
```

Full MADR is appropriate when several stakeholders must approve a decision; for a single-developer codebase the ceremonial fields add ritual without information. ROADMAP M1 calls for "lightweight ADRs (~1 page each)" — full MADR overshoots that target.

#### Diagram tool: Mermaid vs. PlantUML vs. exported images

```markdown
# Rejected (a) — PlantUML
@startuml
participant User
participant API
User -> API: POST /sessions
@enduml
# Requires a renderer; GitHub doesn't render @startuml natively.

# Rejected (b) — exported PNG
![sequence](./diagrams/pdf-native-sequence.png)
# Diagrams drift from source; binary diffs are unreviewable.

# Chosen — Mermaid in fenced code block
\`\`\`mermaid
sequenceDiagram
    User->>API: POST /sessions
\`\`\`
# GitHub renders inline; diff-friendly text source; no external tools.
```

GitHub natively renders Mermaid in `.md` files — readers see diagrams without cloning, and edits show up as readable diffs. PlantUML needs a renderer and produces images; PNGs lose the editable source. The ROADMAP "Equip" entry for Mermaid (§ Knowledge Map) aligns with this choice.

#### File location: `docs/decisions/` vs. root-level ADRs vs. `.adr/`

```markdown
# Rejected (a) — root-level ADRs
ADR-0001-llm-provider.md
ADR-0002-native-pdf.md
# Pollutes repo root with 4+ files; doesn't scale.

# Rejected (b) — hidden directory
.adr/0001-llm-provider.md
# Out of sight, out of mind for new contributors.

# Chosen — visible docs/decisions/
docs/decisions/0001-llm-provider-strategy.md
# Standard convention (cf. arc42, MADR examples); discoverable; linked from README.
```

`docs/decisions/` is the convention used by [adr-tools](https://github.com/npryce/adr-tools), arc42, and MADR examples. Root-level ADRs would push past the 8-files-in-root threshold where repos start feeling cluttered.

---

## 6. Verification logs

Verifications run on 2026-05-09 against the working tree just prior to commit.

### Phase 1: ARCHITECTURE.md
- File exists at repo root: `ARCHITECTURE.md` (15 KB).
- Mermaid `flowchart` block present (the Component view in section 3).
- Every top-level directory in section 4 (`backend/`, `frontend/`, `modules/`, `config/`, `data/`, `tests/`, `utils/`, `scripts/`, `docs/`, `learning-docs/`).
- All five services named and described in section 5.
- All five API route modules named with their surfaces listed in section 6.
- Persistence boundaries (six SQLite tables + filesystem layout) listed in section 7.
- All three ingress points named in section 8.
- Module boundaries placeholder noting the M4 formalization in section 9.

### Phase 2: FLOW.md
- File exists; replaces the 8-line stub.
- Three Mermaid `sequenceDiagram` blocks for the three ingestion paths (sections 2, 3, 4).
- One Mermaid `stateDiagram-v2` for the session lifecycle (section 5).
- One Mermaid `sequenceDiagram` for the prompt-evolution feedback loop (section 6).
- Session statuses match `backend/db/models.py SessionStatus` (PENDING, PROCESSING, READY, REVIEWING, FINALIZED, FAILED).
- Total Mermaid blocks: 5 (4 sequenceDiagram, 1 stateDiagram-v2).

### Phase 3: ADRs
- Four files in `docs/decisions/` numbered 0001–0004, all dated 2026-05-09 with `Status: Accepted`.
- Each follows the lightweight MADR template (Status / Context / Decision / Consequences / References).
- ADR sizes are within the ~1-page target band (40–80 lines each, give or take).

### Phase 4: README Documentation section
- `## Documentation` section added to `README.md` between the existing "Architecture" and "Installation" sections.
- Links to: ARCHITECTURE.md, FLOW.md, ROADMAP.md, docs/decisions/, learning-docs/.

### Constraints respected
- No Python or TypeScript source files modified.
- No frontend or backend dependency changes.
- No new tests added (M5/M6 territory).
- ADRs document current state, not aspirational architecture.

## 7. Mermaid diagram inventory

Across the two diagrammed documents:

| Document | Block | Type |
|----------|-------|------|
| `ARCHITECTURE.md` § 3 | Component view | flowchart LR |
| `FLOW.md` § 2 | Path A: PDF + Anthropic | sequenceDiagram |
| `FLOW.md` § 3 | Path B: PDF + OpenAI / fallback | sequenceDiagram |
| `FLOW.md` § 4 | Path C: Markdown ZIP + Anthropic | sequenceDiagram |
| `FLOW.md` § 5 | Session lifecycle | stateDiagram-v2 |
| `FLOW.md` § 6 | Prompt-evolution feedback loop | sequenceDiagram |

Total: 6 Mermaid diagrams (1 flowchart, 4 sequenceDiagram, 1 stateDiagram-v2).

## 8. Files created / modified in this milestone

Created:
- `ARCHITECTURE.md`
- `docs/decisions/0001-llm-provider-strategy.md`
- `docs/decisions/0002-native-pdf-default.md`
- `docs/decisions/0003-prompt-evolution-rationale.md`
- `docs/decisions/0004-frontend-stack.md`

Modified:
- `FLOW.md` (replaced the 8-line skeleton with the expanded version)
- `README.md` (added the `## Documentation` section)
- `REVIEW.md` (this file: status flips, verification logs, completion timestamps)

