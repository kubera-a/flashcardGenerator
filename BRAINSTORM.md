# Brainstorm: RAG Knowledge Base + Paper Library + Concept Linking

**Status:** Draft 1, written 2026-05-11. Awaiting parallel critique agents (product/UX, technical-feasibility, build-cost, integration).

## Vision

Today flashcardGenerator generates Anki cards from a single uploaded PDF and exports them. The user has asked for two new capabilities that compound:

1. **RAG over uploaded documents** — when a generated card asks something the user doesn't know, they should be able to click an "explain" or "brush up" affordance and immediately see the *relevant passage from the source document* plus an LLM-generated mini-tutorial grounded in that passage. Documents become a persistent knowledge base, not a one-shot input.
2. **Paper library + concept linking** — users (especially academic ones) accumulate dozens to hundreds of papers over time. They want to keep them all (PDF uploads or Zotero sync) in one place, and have the system *link cards and concepts to the underlying papers*: clicking a card concept like "post-training of LLMs" surfaces the papers in the library that cover it, with auto-retrieved snippets.

These two systems are not separate — they share a vector store, an embedding model, a chunking strategy, and a retrieval API. Building them as one cohesive subsystem is much cheaper than building two parallel ones. The differentiator between them is *scope of corpus* (one PDF for RAG-explain vs. a whole library for paper-linking) and *trigger surface* (per-card affordance vs. standalone search/library page).

This brainstorm proposes the system, then queues questions for `/survey`.

---

## User flows

### Flow 1 — "Explain this card" (RAG over the card's source PDF)

```
User is reviewing card 42 in session 7 (the session for "Attention Is All You Need.pdf").
Card front:  "What is multi-head attention and why does it help?"
User clicks: [Explain ▾]
System:      retrieves top-3 passages from the same PDF that match the card's concept,
             feeds them + the card to the LLM with a "teach me" system prompt,
             streams a 200-word explanation back, with inline citations [p.3], [p.4].
User can:    expand citations to see the underlying passage, dismiss the explanation,
             or trigger "rewrite this card" if the LLM's explanation suggests a better
             front/back than what was generated.
```

### Flow 2 — "Ask the knowledge base" (RAG over the user's whole library)

```
User opens the new "Ask Library" page.
Types:       "What are the major post-training techniques for LLMs?"
System:      retrieves top-N passages across ALL the user's documents (not just one PDF),
             grouped by source paper. Lists the papers in relevance order on the left,
             top retrieved snippets per paper on the right.
             LLM generates a synthesis on top, with [Paper-name, p.N] citations
             linking to the papers and to the specific pages.
User can:    click a citation to open the paper at that page (PDF viewer side-panel),
             or "generate cards from this synthesis" — kicking off the existing card-gen
             pipeline but seeded with the synthesis instead of a raw upload.
```

### Flow 3 — "Concept → papers" (concept-linking on the review screen)

```
On the review screen, a card mentions "RLHF" in its front or tags.
The card has a small chip: [RLHF (3 papers, 7 passages)].
User clicks: a popover lists the 3 papers in the library that cover RLHF, with
             title, year, top snippet, and "open paper" / "generate cards from this paper"
             buttons.
User can also: in the library page, see a "concepts" tab listing all extracted concepts,
             clickable. Clicking a concept shows the cards + papers + snippets associated.
```

### Flow 4 — "Import library from Zotero"

```
User opens Settings → Library Sources.
Clicks: [Connect Zotero].
Authenticates: via Zotero API key (user-provided; we don't need an OAuth app for personal use).
System: fetches the user's Zotero library (collections + items + attachments).
        For items with PDF attachments, downloads them. For items without, stores
        metadata only (still searchable by title/abstract/tags).
        Chunks + embeds in the background. UI shows progress.
After:  Library page lists all imported items + uploaded items in one unified view.
        Filters: by collection (Zotero), by tag (Zotero + user-added), by year, by author.
        Search: title, author, abstract, full-text (RAG-backed).
Sync:   re-pull from Zotero on demand or on a schedule; new items are auto-chunked.
```

---

## Components

```
┌─────────────────────────────────────────────────────────────────────┐
│                     Frontend (React + Vite)                          │
│                                                                       │
│  ReviewPage  ── [Explain ▾]   AskLibraryPage   LibraryPage           │
│      │                │              │              │                 │
│      ▼                ▼              ▼              ▼                 │
└─────────────────────────────────────────────────────────────────────┘
              ┌─────────────────────────────────────┐
              │       Backend (FastAPI)              │
              │                                       │
              │   /api/v1/rag/explain                │
              │   /api/v1/rag/ask                    │
              │   /api/v1/library/items              │
              │   /api/v1/library/zotero/sync        │
              │   /api/v1/concepts/<id>/papers       │
              └─────────────────────────────────────┘
                            │
              ┌─────────────┼─────────────┐
              ▼             ▼             ▼
     ┌──────────────┐ ┌──────────┐ ┌──────────────┐
     │  Knowledge   │ │ Concept  │ │   Zotero     │
     │   Service    │ │ Service  │ │  Adapter     │
     │              │ │          │ │              │
     │ - chunking   │ │ - extract│ │ - API client │
     │ - embedding  │ │ - link   │ │ - PDF dl     │
     │ - retrieval  │ │ - cluster│ │ - sync       │
     │ - RAG gen    │ │          │ │              │
     └──────────────┘ └──────────┘ └──────────────┘
              │             │             │
              └─────────────┼─────────────┘
                            ▼
              ┌─────────────────────────────┐
              │     Storage layer            │
              │                              │
              │  SQLite (existing) + vec ext │
              │   ├── papers                 │
              │   ├── chunks                 │
              │   ├── chunk_embeddings (vec) │
              │   ├── concepts               │
              │   ├── concept_chunks (M2M)   │
              │   ├── concept_cards (M2M)    │
              │   └── zotero_sync_state      │
              │                              │
              │  Filesystem: data/papers/<id>/{pdf,images}/...│
              └─────────────────────────────┘
```

### Component responsibilities (1-paragraph each)

- **Knowledge Service** — owns chunking, embedding, vector search, and the RAG generation pipeline (retrieve → rerank → prompt-build → LLM call → stream). Builds on the existing `LLMInterface` for the generation step. Returns retrieved passages + the streamed answer + citation metadata. This is the heart of both Flow 1 and Flow 2.
- **Concept Service** — extracts concepts from cards and chunks (technique TBD via `/survey`), maintains a concept index, computes inter-concept and concept-to-paper links. Powers Flow 3. Has no direct UI — feeds the library and review screens.
- **Zotero Adapter** — adapter around the Zotero web API (per-user API key, no OAuth app needed for personal-library access). Polls/syncs items, downloads PDF attachments, normalizes Zotero metadata into our schema. Powers Flow 4.
- **Storage layer** — extends the existing SQLAlchemy schema with a Paper-centric model. A paper has many chunks; chunks have embeddings (vector column via `sqlite-vec` extension, per the earlier `SURVEY.md`); concepts have many-to-many links with chunks and cards. Zotero sync state is tracked per user (currently single-user, schema future-proofed for multi-user).

---

## Technical axes (each axis becomes a `/survey` question)

### Axis 1 — Chunking strategy

**Options to compare:**
- Fixed-size (token-window, e.g., 512 tokens, 50-token overlap) — simplest, robust, widely used.
- Semantic chunking (split on natural boundaries: paragraph, section, page) — better recall for cohesive concepts.
- Hierarchical (small chunks for retrieval + parent chunks for context expansion) — Anthropic's "contextual retrieval" pattern.
- Late chunking (embed the whole doc, chunk the embeddings) — high recall, requires long-context embedding models.
- Page-as-chunk for native-PDF Anthropic path (reuses what M2 already does).

**Trade-offs:** retrieval recall vs. precision, embedding cost, storage size, latency, ease of citation.

### Axis 2 — Embedding model + vector storage

This is partially covered by the existing `SURVEY.md`'s vector-search recommendation: **OpenAI `text-embedding-3-small` (512 dims) + `sqlite-vec`** for the minimal-viable combo. Decision is to reuse that survey's conclusion. New sub-question: does the RAG use case (longer queries, more semantic nuance) push us to `text-embedding-3-large` or Voyage `voyage-3` instead? — `/survey` should validate the embedding choice for *query-heavy* RAG vs. the *card-heavy* dedupe case the prior SURVEY assumed.

### Axis 3 — Retrieval algorithm

**Options:**
- Pure dense retrieval (cosine over `sqlite-vec`).
- Hybrid (dense + BM25 keyword via SQLite FTS5).
- Hybrid + reranker (Cohere rerank, Voyage rerank, or local cross-encoder).
- Multi-query retrieval (LLM rephrases the query 3 ways, take union).

**Trade-offs:** recall, precision, added latency, added cost (rerankers are per-call), implementation complexity.

### Axis 4 — Generation pattern

**Options:**
- Simple RAG (retrieve → stuff context → generate). Most common, lowest latency.
- Query decomposition (LLM splits "complex question" into sub-queries, retrieves per sub-query). Better on multi-hop.
- Self-RAG (model decides what to retrieve and verifies post-hoc). Higher cost, better grounding.
- Citation-first (LLM is prompted to emit citations inline, validated against retrieved chunks). Higher trust UX.

**Trade-offs:** answer quality, latency, cost, complexity. Likely answer: simple RAG for Flow 1, citation-first for Flow 2, query-decomposition deferred.

### Axis 5 — Concept extraction & inter-paper linking

**Options:**
- LLM-prompted extraction (per chunk, "list the 3-5 key concepts as JSON"). Easy, but inconsistent across chunks.
- Entity recognition (spaCy NER + scientific vocabularies like UMLS). Deterministic but coverage gap for fast-moving CS topics.
- Embedding-based clustering of chunks → label each cluster with an LLM. Bottom-up; aligns with what's actually in the corpus.
- Taxonomy/ontology mapping (e.g., ACL anthology terms, MeSH, ACM CCS). Rigorous but maintenance burden.

For inter-paper linking:
- Concept-mediated (papers A and B both have concept "RLHF" → linked).
- Citation-mediated (parse references from the paper's bibliography → link to other papers in the library if present).
- Embedding-mediated (paper-level embeddings → nearest neighbours).

### Axis 6 — Zotero integration

**Options:**
- Zotero Web API directly (REST + API key per user; requires user to generate one in their Zotero settings). Pulls items, attachments, and metadata.
- Zotero Local API (the Zotero desktop app exposes a local HTTP endpoint at `localhost:23119/api`). Requires the desktop app to be running.
- Better-BibTeX export (`.bib` file dumped by the user, parsed by us). Manual but offline-friendly.

**Trade-offs:** sync freshness, dependency on Zotero desktop being open, user-friction of API-key setup. Likely answer: Web API as primary, manual `.bib` upload as fallback.

### Axis 7 — UI shape

**Options for Flow 1 (per-card explain):**
- Inline expansion below the card.
- Side-panel popping out.
- Modal overlay.

**Options for Flow 2 (Ask Library):**
- Standalone full-screen page.
- Sidebar on every page.
- Floating chat widget.

**Options for Flow 3 (concept chips):**
- Inline chips on the card.
- Concepts tab in the library page only.
- Both.

---

## Integration with the existing flashcardGenerator

This is **additive**, not a rewrite:

- **Existing `LLMInterface`** is reused for the RAG generation step (Flow 1 + 2). The `_RETRY_LLM` decorator and JSON helper apply unchanged. We may add a `stream_generate` variant for streaming RAG answers.
- **Existing `session_service`** stays the system of record for card-generation sessions. The new "paper library" is a separate table (Paper) from sessions — a session refers to a paper but lifecycle differs (sessions are short-lived; papers are long-lived).
- **Existing `pdf_service` and `markdown_processor`** are reused for ingesting new uploads into the library. The library upload path can be a thin wrapper that calls the same code but persists the paper independently of a generation session.
- **Existing `LLM_CONFIG` in `config/settings.py`** extends to include embedding model defaults (M3's pattern).
- **Existing frontend stack** (React 19 + TanStack Query + react-router) just adds two new pages (Library, AskLibrary) and one new component on ReviewPage (the Explain panel).

### What we *don't* touch in v1

- `prompt_evolution_service` — orthogonal.
- `anki_integration` / `anki_connect` — export remains the same.
- The existing review/edit/approve/reject workflow on cards — unchanged.

---

## Open questions (these feed the `/survey` agents)

1. **Embedding model for RAG queries** — does the prior `SURVEY.md` decision (text-embedding-3-small, 512 dims) hold up for longer natural-language queries, or do we need `large` / Voyage? *(Axis 2 sub-question.)*
2. **Reranker yes/no for v1** — at <10K chunks across a small library, does a reranker pay off? *(Axis 3.)*
3. **Streaming UX** — Server-Sent Events vs. WebSocket vs. polling for streaming the LLM answer to the frontend? *(Axis 7 sub-question.)*
4. **Concept disambiguation** — "Attention" the ML concept vs. "attention" the cognitive-science term — how does the system resolve when the corpus mixes domains? *(Axis 5.)*
5. **Zotero scope** — sync a single collection, all collections, only items with a specific tag? Granularity affects sync time and UX. *(Axis 6.)*
6. **Multi-user readiness** — even though the project is single-user today, do we design the schema with `user_id` columns now? Aligns with `NEXT-STEPS.md` B2.1.

---

## What v1 *must* deliver vs. what's nice-to-have

**Must (v1):**
- Upload PDFs that go into a persistent library (not just a transient session).
- Chunk + embed every paper in the library.
- "Ask Library" page that does RAG across the whole library with citations.
- "Explain this card" affordance using the card's source paper.
- Library page showing all papers with title/year/source (upload vs. Zotero).
- Zotero Web API import (manual trigger).

**Nice-to-have (v1.5+):**
- Concept-chip linking on cards.
- Auto-sync from Zotero on schedule.
- Reranker.
- Query decomposition.
- Inter-paper visualization (graph view of concept connections).
- Better-BibTeX `.bib` upload fallback.

---

## Process notes for the critique agents

When you spawn the four parallel critique agents, please push hard on:

- **Scope creep.** Is concept-extraction + inter-paper linking + Zotero + RAG too much for one roadmap? Should we split into two roadmaps and ship the RAG one first?
- **Schema commitments.** Once a Paper / Chunk / Concept schema is in production, migrations get costly. Are the column choices defensible?
- **Existing code overlap.** Do the new services duplicate logic already in `session_service` or `pdf_service`? Are we re-implementing chunking when M2's PDF handling already chunks?
- **Latency budget for the per-card "Explain"**. If a user clicks "Explain" and waits 8s, they'll stop using it. What's the budget, and which axis decisions drive it?
- **Zotero API limits.** Real numbers: rate limits, attachment download mechanics, etc. The brainstorm hand-waves this.
- **What's the simplest credible v1.** Push back on every "nice-to-have" being moved into v1.

The critique outputs feed into a synthesis pass (BRAINSTORM v2) before `/survey` is run.
