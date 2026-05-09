# Best Practice 07 — ADR / Decision Log Discipline

**Architectural Decision Records (ADRs) capture the reasoning behind architectural choices in 1-page Markdown files, committed alongside the code, in a `docs/decisions/` directory. Decisions explain *why*, not *what*.**

---

## Why this matters in flashcardGenerator

The codebase has multiple decisions that have shaped the architecture but live nowhere as written reasoning:

- Why use both Anthropic native PDF *and* PDF text extraction? (Two paths, with capability-flag dispatch.)
- Why is the prompt evolution a manual-accept loop instead of auto-applied? (Versioning + human-in-loop are intentional.)
- Why React + Vite + react-query rather than Next.js? (Single-page app, no SEO, simpler deployment.)
- Why is the LLM provider list "Anthropic + OpenAI" rather than abstract via a Strategy pattern? (Naive-first; revisit with a third provider.)

These are real decisions with real trade-offs. Without ADRs, the next contributor reads `if self.provider == "openai"` and asks "why didn't we use a Strategy pattern here?" and you spend 20 minutes in chat explaining. The next contributor after that asks the same. Multiply by every decision in the codebase, and you've created a permanent oral-tradition tax.

The ROADMAP M1 deliverable is `docs/decisions/0001-llm-provider-strategy.md`, `0002-native-pdf-default.md`, `0003-prompt-evolution-rationale.md`, `0004-frontend-stack.md`. This best-practice doc is the discipline behind those four files: how to write ADRs that future-you (and anyone else) will read.

---

## What is an ADR

A short text file (1-2 pages) capturing one architectural decision. Format:

- **Number**: `0001-`, `0002-`, ... in chronological order. Never reuse, never gap.
- **Title**: a verb-phrase or sentence ("Use Anthropic native PDF as default for PDF inputs").
- **Status**: Proposed / Accepted / Superseded / Deprecated.
- **Context**: what problem are we solving? what facts are constraining us?
- **Decision**: what did we choose, in active voice ("We will use ...").
- **Consequences**: what becomes easier? harder? what tradeoffs are accepted?

The format matters less than the discipline. Below is a working template.

---

## ADR template

```markdown
# 0001 — Use Anthropic native PDF as default for PDF inputs

## Status

Accepted (2026-05-09)

## Context

flashcardGenerator processes PDFs to generate flashcards. Two technical paths exist:

1. **Native PDF**: Send the PDF as a base64-encoded `document` content block to Anthropic's
   `messages.create` API. Claude reads the PDF directly, including layout, charts, and
   figures.
2. **Text extraction**: Parse the PDF with `pdfminer.six` / `PyPDF2`, chunk the text, and
   send as a regular text prompt. Works with any LLM.

Constraints:
- We support both Anthropic and OpenAI as providers.
- Many users upload technical documents with diagrams; layout fidelity matters.
- Anthropic's native PDF support has hard limits: 100 pages, 32MB.
- Anthropic native PDF uses more tokens per page than text extraction.

## Decision

We will default to **Anthropic native PDF** when the user has selected the Anthropic
provider, with a `use_native_pdf` flag in session metadata defaulting to `true`. Users
can disable native PDF mode in the upload UI for cost-conscious workflows.

When OpenAI is the selected provider, we always fall back to text extraction (OpenAI
does not currently support native PDF in the chat API in our integration).

## Consequences

**Positive:**
- Better card quality on documents with figures, equations, and complex layout.
- Less code duplication in the common path (no chunking logic for the Anthropic + native
  path).
- The user has control: cost-conscious users can flip the flag.

**Negative:**
- Adds a `supports_native_pdf()` method to `LLMInterface`, leaking provider details into
  capability dispatch.
- The 100-page limit must be enforced before the API call (see ADR 0005 if added).
- Higher token cost for the default path.

**Trade-off accepted:**
- We pay more tokens for better quality on the common case (Anthropic + technical PDF).
- We accept that adding a third provider with native PDF support (e.g., Gemini) will
  require updating `supports_native_pdf` and possibly refactoring to a capability dict —
  see ADR 0006 if/when added.
```

That's an ADR. ~250 words. Future-you reads it in 90 seconds and knows the shape of the decision.

---

## When to write an ADR

Write one when:

- **You're choosing between alternatives that aren't obvious.** "Should we use SQLite or PostgreSQL?" is ADR-worthy. "Should we use Python or COBOL?" is not — the answer is obvious for this app.
- **You're committing to a constraint that will be expensive to reverse.** Choice of frontend framework, database, deployment target, primary LLM provider.
- **Your reasoning includes "we considered X but rejected it because Y."** That rejected option will keep coming up; write down why it's rejected.
- **You discover a non-obvious gotcha that informs the design.** "Anthropic's PDF limit is 100 pages" → an ADR for "we don't support PDFs over 100 pages."
- **The decision is a deliberate trade-off the user community might disagree with.** Like "naive-first over Strategy pattern" — without an ADR, every code reviewer asks the same question.

Don't write one when:

- The decision is obvious or trivial. ("Use UTF-8 encoding.")
- The decision is forced. ("We use FastAPI because we already use FastAPI.")
- You're refactoring within an existing decision's bounds. (Reordering function arguments is not an ADR.)
- You're documenting "how it works." That's `ARCHITECTURE.md` / `FLOW.md` territory.

---

## ADR numbering and immutability

ADRs are **append-only**. Once `0001` is written, it stays. If the decision changes, write `0008 — Switch from X to Y, supersedes 0001` and update `0001`'s Status to `Superseded by 0008`.

Why immutable: if you edit `0001` to reflect the new decision, future-you reads it and thinks the new decision was the original one. The git log captures the change but nobody reads git logs to understand decisions. The ADR file *is* the documentation; updating it loses the history.

```markdown
# 0001 — Use Anthropic native PDF as default

## Status

Superseded by [0008](./0008-switch-to-on-demand-pdf-extraction.md) (2027-03-15)

[Original decision below kept for context.]
```

---

## ADR storage

Place ADRs at `docs/decisions/NNNN-kebab-case-title.md`. ROADMAP M1 specifies this exact path.

```
docs/
└── decisions/
    ├── 0001-llm-provider-strategy.md
    ├── 0002-native-pdf-default.md
    ├── 0003-prompt-evolution-rationale.md
    ├── 0004-frontend-stack.md
    ├── README.md   (optional: index/log of all ADRs)
    └── template.md (optional: the empty ADR template)
```

A `README.md` in the decisions folder helps:

```markdown
# Decision Log

| ID   | Title                              | Status     | Date       |
|------|------------------------------------|------------|------------|
| 0001 | LLM provider strategy              | Accepted   | 2026-05-09 |
| 0002 | Native PDF as default              | Accepted   | 2026-05-09 |
| 0003 | Prompt evolution as manual-accept  | Accepted   | 2026-05-09 |
| 0004 | Frontend stack: React + Vite       | Accepted   | 2026-05-09 |

To add a new ADR, copy `template.md` to `NNNN-title.md`, fill in, commit.
```

This index is the entry point. A new contributor reads it once and knows what big decisions exist.

---

## Putting it together: an M1 ADR-writing pass

The four ADRs M1 calls for, with one-paragraph summaries of what each should say:

### 0001 — LLM provider strategy

**Decision:** Two providers (Anthropic + OpenAI), branching via `if self.provider == "X"` rather than a Strategy / dispatch dict / factory. Naive-first per the ROADMAP's Elevate item.

**Reasoning:** Two providers is below the threshold where Strategy pattern's overhead pays off. The if-elif is 3 lines. Adding a third provider (Gemini, local Ollama) is the trigger to revisit.

**Consequences:** Easy to read for now. Adding a third provider triples the elif chain. ADR 0008 will likely supersede this if a third is added.

### 0002 — Native PDF as default

(See template above for the full text.)

### 0003 — Prompt evolution as manual-accept

**Decision:** Suggested prompt improvements are stored as `PromptSuggestion` rows; users explicitly accept on `/prompts` page. No auto-apply. All prompt versions are retained.

**Reasoning:** Auto-applying LLM-suggested improvements creates a closed loop with humans only loosely in it; prompts drift unpredictably. Manual accept + versioning + rollback is the safety net.

**Consequences:** Higher friction for users (one click per suggestion). Lower risk of unsupervised drift. Versioning enables rollback.

### 0004 — Frontend stack: React + Vite + react-query

**Decision:** React 19 with Vite for build, react-query for server state, react-router-dom for routing. No Next.js, no SSR.

**Reasoning:** Single-page app, no SEO requirement, no server components needed. Vite's dev server is fast. react-query handles upload polling and caching cleanly.

**Consequences:** Static-asset deployment is simple (any CDN, or `Dockerfile` serves built `dist/`). No SSR means initial load is JS-heavy but acceptable for an authenticated tool.

Each of the four is roughly 250-400 words. Half a working day to write them all. Once written, they keep paying back forever.

---

## ADR vs other docs

| Doc type | Lives in | Tells you... | Updated when |
|----------|----------|--------------|---------------|
| **README** | Repo root | What this is, how to run | New deployment / setup |
| **ARCHITECTURE** | Repo root | What runs where, module map | Module structure changes |
| **FLOW** | Repo root | Request-level traces | Code paths change |
| **ADR** | `docs/decisions/` | Why we picked X over Y | New decision (immutable old) |
| **CHANGELOG** | Repo root or releases | What changed in version N | Each release |

ADRs are not architecture docs. They're *decision* docs. ARCHITECTURE.md may say "we use Anthropic native PDF as the default path"; ADR 0002 explains *why* and what alternatives we rejected.

---

## Common Mistakes

- **Editing an ADR to reflect a new decision.** History lost. Append `0008 — supersedes 0001` instead.
- **Writing ADRs after the fact for things that are obvious.** Wastes effort. Prioritize ADRs for non-obvious choices.
- **ADRs that describe implementation rather than decision.** "We added a `_call_anthropic_with_pdf` method" is implementation. The ADR is "We chose to dispatch to provider-specific methods rather than a generic `_call(content)` method, because [...]."
- **Long ADRs that try to be a textbook.** 1-2 pages, never more. If you have more to say, link to a separate explainer doc and keep the ADR focused.
- **Putting ADRs in JIRA / Notion / Confluence.** Outside the repo, they drift. Code and reasoning belong together.
- **Numbering conflicts in branches.** Two parallel branches both use `0008`. Resolve at merge by renumbering one. (For a single-developer repo this rarely happens.)
- **Skipping Status field.** "Is this still the current decision?" should be answerable in 5 seconds.

---

## References

- The original ADR pattern (Michael Nygard, 2011): https://cognitect.com/blog/2011/11/15/documenting-architecture-decisions
- ADR templates collection: https://github.com/joelparkerhenderson/architecture-decision-record
- The "log of decisions" idea (Spotify, ThoughtWorks tech radar): https://www.thoughtworks.com/radar/techniques/lightweight-architecture-decision-records
- The book that made this a mainstream practice: *Building Evolutionary Architectures* (Ford, Parsons, Kua)

This codebase's relevant files:

- `docs/decisions/` (created in M1 — currently does not exist)
- `ROADMAP.md` Milestone 1 section (specifies which 4 ADRs M1 produces)
