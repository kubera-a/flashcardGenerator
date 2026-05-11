# Critique: BRAINSTORM.md — Product / UX lens

**Summary.** The brainstorm correctly intuits two strong user needs (in-context "brush up" and library-wide concept browsing), but it expresses them as *four* surfaces when the user's quotes really only justify *two*, and it gold-plates the second one with concept extraction, Zotero sync, and a graph view before validating that anyone wants those. The biggest product risk is not technical — it is that Flow 1 ("Explain") and Flow 2 ("Ask Library") are so similar in user intent that most users will adopt one and abandon the other, and the brainstorm doesn't acknowledge that overlap or decide which is the canonical entry point. The biggest UX risk is failure-mode hand-waving: hallucinated citations, empty libraries, half-synced Zotero, and concept noise are all glossed, and any one of them can silently make the feature feel broken.

---

## Findings (ranked by severity)

### CRITICAL-1 — Flow 1 and Flow 2 compete for the same user intent and the brainstorm does not arbitrate

**Severity:** Critical
**Evidence:**
> "1. **RAG over uploaded documents** — when a generated card asks something the user doesn't know, they should be able to click an 'explain' or 'brush up' affordance..."
> Flow 1: "User clicks: [Explain ▾] … streams a 200-word explanation back."
> Flow 2: "User opens the new 'Ask Library' page. Types: 'What are the major post-training techniques for LLMs?'"

The user's stated problem is "I don't understand a concept on a card, surface the paper passage and explain it." That is *exactly* Flow 1. Flow 2 ("Ask Library") is a different product — a research-assistant chat over a corpus — and is not grounded in the user's quotes at all. The brainstorm treats them as peers ("these two systems are not separate"), but from a product standpoint they have different jobs, different entry points, and different success criteria. In practice a user who has a card open and a concept they don't know will *always* prefer the one-click Explain to context-switching to a separate page and typing a query. Conversely, a user who wants to explore the whole library has no card-anchored context to start from. The brainstorm needs to decide: is the headline feature Explain (anchored to cards) or Ask (free-floating research), or both with a clear rationale for why both?

**Recommended change:** Pick Flow 1 as v1's headline. Demote Flow 2 to v1.5 and validate demand first by counting how often Explain users open the citation in full-PDF view — that's the signal they want library-wide search.

---

### CRITICAL-2 — Concept-extraction and chips are speculative; the user did not ask for them

**Severity:** Critical
**Evidence:**
> User quote (paraphrased from prompt context): "interested in the post-training portion of LLMs they should be able to click on the concepts, get linked to the paper or the snippets get auto retrieve."
> Brainstorm Flow 3: "The card has a small chip: `[RLHF (3 papers, 7 passages)]`."

The user's quote can be satisfied by Flow 1 alone (clicking *the card text* triggers retrieval), or by a card-level "Find related papers" button. Flow 3 invents a whole concept-extraction subsystem (Axis 5 lists four extraction strategies plus three linking strategies — seven design decisions) to support a UI element no one has asked for. Concept extraction is also where the system can most easily look stupid: inconsistent extraction across chunks ("RLHF" vs "Reinforcement Learning from Human Feedback" vs "RL from human feedback"), domain ambiguity ("Attention" listed as open question #4), and concept inflation (a chip on every card, half of them irrelevant). This is the single largest source of scope creep in the doc.

**Recommended change:** Remove concept chips from v1. Replace Flow 3 with a card-level "Find papers about this card" button that runs the same retrieval as Flow 1 but scoped library-wide. No extraction step, no M2M tables, no concepts table.

---

### HIGH-1 — Zotero in v1 is premature; the user said "library", not "Zotero"

**Severity:** High
**Evidence:**
> Must list: "Zotero Web API import (manual trigger)."
> Axis 6 lists three Zotero integration paths, each with non-trivial UX (API key generation, desktop app dependency, .bib parsing).

Zotero is a power-user affordance. The user's stated need is "keep all my papers in one place so I can link cards to them." A persistent local PDF library satisfies that without a single Zotero call. Putting Zotero in v1 forces decisions on auth UX (API key paste is fiddly), sync semantics (what if a Zotero item is deleted? do we cascade?), partial-sync states (some PDFs downloaded, others metadata-only), and rate limits — all before the core RAG loop has been validated. The "metadata only, still searchable by title/abstract/tags" line is especially worrying because it creates a second class of library item that the rest of the system has to be aware of forever.

**Recommended change:** v1 = local upload only. Add a "Zotero import" entry to v1.5 alongside a deliberate decision on whether `.bib` upload (offline, deterministic) is actually the better first integration.

---

### HIGH-2 — Failure modes are absent from every flow

**Severity:** High
**Evidence:** No mention in Flows 1-4 of what the user sees when: the LLM cites a passage that doesn't exist; retrieval returns nothing; Zotero sync stalls at 30%; embedding fails for one PDF in a batch; the source PDF has been deleted but cards referencing it still exist.

For a feature whose value proposition is *trust* ("here's where this came from in the paper"), unhandled failure modes can silently corrupt the entire user experience. A single hallucinated citation that the user clicks and gets "passage not found" undermines confidence in every citation thereafter. The brainstorm says Flow 2 will do "citation-first (LLM is prompted to emit citations inline, validated against retrieved chunks)" — good — but the validation behavior is undefined: do invalid citations get stripped, flagged inline, or block the response?

**Recommended change:** Add a "Failure modes" subsection to each flow listing the 3-5 most likely failures and the intended UX. At minimum: empty retrieval, invalid citation, partial Zotero sync, missing source PDF, slow embedding.

---

### HIGH-3 — Latency budget for Explain is unstated and the proposed pipeline will blow past it

**Severity:** High
**Evidence:**
> Process notes: "If a user clicks 'Explain' and waits 8s, they'll stop using it. What's the budget…"
> Flow 1: "retrieves top-3 passages… feeds them + the card to the LLM with a 'teach me' system prompt, streams a 200-word explanation back"

The brainstorm acknowledges the budget question but doesn't answer it. From a UX standpoint, perceived latency for an inline expansion is ~300ms to first feedback (loading state) and ~1.5-2s to first token. The proposed pipeline (embedding the card text → vector search → optional rerank → context-build → streaming LLM call) is *fine* but only if streaming starts ≤1s and no rerank is on the critical path. The streaming UX itself is parked as open question #3, which is the wrong place for it — it's a product question, not a "later" question, because it determines whether Explain feels instant or sluggish.

**Recommended change:** State a target: skeleton in <300ms, first streamed token in <1.5s, full answer ≤6s. Mandate SSE for v1. Defer reranking out of the critical path; if used, run it asynchronously and reorder citations after the answer is rendered.

---

### MEDIUM-1 — "Library" vs "Knowledge Base" vs "Papers" — three names, one thing

**Severity:** Medium
**Evidence:**
> Title: "RAG Knowledge Base + Paper Library + Concept Linking"
> Flow 2: "Ask the knowledge base"
> Flow 4: "Library Sources"
> Schema: `papers` table
> Page name: "Ask Library"

Users have no way to know that "knowledge base", "library", and "papers" are the same store. The brainstorm itself uses all three interchangeably within the same document. This will leak into the UI: a settings page that says "Library Sources" but a search page that says "Knowledge Base" looks like two different features. There is also a real conceptual gap between "an upload that generated cards" (transient, session-scoped) and "an item in the library" (persistent, indexed), and the brainstorm punts on whether the *same upload event* produces both — see the "session refers to a paper but lifecycle differs" sentence, which doesn't actually explain the UX.

**Recommended change:** Standardize on "Library" everywhere user-facing; reserve "knowledge base" for internal architecture docs. Decide and document: does every PDF upload automatically add to the Library, or is it opt-in? My recommendation: automatic, with a "remove from library" option per item.

---

### MEDIUM-2 — Empty states and edge cases are missing

**Severity:** Medium
**Evidence:** No mention of: first-time user opening Library with zero papers, user with one paper opening "Ask Library", library with 500+ items overflowing the page, concept tab with zero extracted concepts, search returning zero results.

The Library page and Ask Library page each have at least four empty/edge states that the brainstorm doesn't enumerate. The zero-papers state for Ask Library is particularly important — a chat box with no corpus to chat with will frustrate. The one-paper state is also tricky because it duplicates the per-card Explain (same corpus, different surface). Power-user library scale (hundreds of items) needs filters and pagination — currently mentioned as "Filters: by collection, by tag, by year, by author" in Flow 4, but only in the Zotero context, not as a general library affordance.

**Recommended change:** Add an "Empty states" subsection per UI surface. Default the Ask Library page to a teaching state ("Upload at least one paper to start asking") when the library is empty. Hide the Ask Library nav entry until 2+ papers exist.

---

### MEDIUM-3 — "Generate cards from this synthesis" risks a quality-degradation loop

**Severity:** Medium
**Evidence:**
> Flow 2: "or 'generate cards from this synthesis' — kicking off the existing card-gen pipeline but seeded with the synthesis instead of a raw upload."

This creates a content path where: original papers → LLM synthesis → LLM-generated cards → (later) RAG over those cards' source? → another synthesis → more cards. Each LLM-mediated step loses fidelity. The user winds up with cards whose "source" is a derivative artifact rather than a paper, which complicates Explain (what passage do you cite — the synthesis? the original paper? both?) and makes the Library schema awkward (is the synthesis itself a `paper` row?). The feature also feels speculative — there's no user quote justifying it.

**Recommended change:** Remove from v1. If kept later, store the synthesis with full provenance (which papers contributed which passages) and label generated cards as "synthesis-derived" so users can filter them out.

---

### MEDIUM-4 — Concept-chip count `(3 papers, 7 passages)` is metadata noise

**Severity:** Medium
**Evidence:**
> Flow 3: "The card has a small chip: `[RLHF (3 papers, 7 passages)]`."

A user looking at a card front does not need to know that the term has 7 passages and 3 papers attached. They need to know "is there material here if I'm lost?" — a binary signal. The two numbers compete for attention with the card content. The count is also unstable — adding a paper changes every chip. And the chip itself competes visually with the card's tags, which already exist in the schema.

**Recommended change:** If chips ship at all, use a binary "has supporting material" indicator (a small dot or icon) — no count. Counts can live in the popover that opens on click.

---

### LOW-1 — Onboarding/discoverability for the two new pages

**Severity:** Low
**Evidence:** No mention of how a user finds Library or Ask Library after upgrading. The current product has a clear PDF-upload → review → export flow; this proposal adds two pages off to the side.

Users coming from the existing product will likely never click an unfamiliar nav item without a prompt. The Explain affordance on the review screen has natural discoverability (a button on a card they're already looking at), but the Library page and Ask Library page do not. A one-time tooltip or empty-state CTA after first upload would help.

**Recommended change:** First time a user uploads a PDF post-upgrade, show a one-shot toast "Your papers are now saved to your Library — search across them anytime." Place the Library link prominently in the nav, not buried in Settings.

---

### LOW-2 — "Ask Library" page layout — left-rail papers, right-rail snippets — is dense

**Severity:** Low
**Evidence:**
> Flow 2: "Lists the papers in relevance order on the left, top retrieved snippets per paper on the right. LLM generates a synthesis on top, with [Paper-name, p.N] citations…"

Three regions of information (synthesis, paper list, snippets) on one screen, plus a side-panel PDF viewer on click, is a lot. Users will look at the synthesis and the snippets — the paper list will be redundant with citations in the synthesis.

**Recommended change:** Collapse the paper list into the citation surface in the synthesis (paper name in the citation is enough). Keep snippets as expandable accordions under each citation. One source of truth per piece of info.

---

## What's strong

- **Recognizing the shared substrate.** Calling out that Flow 1 and Flow 2 share an embedding/chunking/retrieval pipeline is correct and prevents two parallel implementations. The "differentiator is scope of corpus" framing is a useful product lens.
- **Citation-first generation for Ask Library.** Right call. Citations validated against retrieved chunks is the only way the "trust" UX works.
- **The integration section.** Explicitly listing what's *not* touched (`prompt_evolution_service`, `anki_integration`, the existing review workflow) is exactly the right discipline for an additive feature.
- **Acknowledging streaming as needed.** Even if the protocol decision is parked, the brainstorm correctly treats streaming as part of the answer — not a polish item.
- **Per-card source paper as the Explain scope.** Anchoring Flow 1 to the *card's* source PDF (not the whole library) is the right product decision. It keeps Explain fast, low-noise, and authoritative.
- **Open question on multi-user readiness.** Asking about `user_id` columns now is forward-thinking and very cheap to honor.

---

## Specific text edits

| # | Old | New |
|---|-----|-----|
| 1 | "These two systems are not separate — they share a vector store…" | "These two flows share infrastructure but serve different user intents. Flow 1 (Explain) is anchored to a card and is the headline v1 feature. Flow 2 (Ask Library) is a broader research surface and is v1.5 contingent on Explain-usage signal." |
| 2 | "The card has a small chip: `[RLHF (3 papers, 7 passages)]`." | "The card may show an unobtrusive dot indicating supporting material exists. Clicking the card's 'Find related' button opens a popover listing relevant papers." |
| 3 | "or 'generate cards from this synthesis'" | (delete this clause and the following sentence) |
| 4 | "Zotero Web API import (manual trigger)." (in Must list) | (move to v1.5 nice-to-have) |
| 5 | "Library page showing all papers with title/year/source (upload vs. Zotero)." | "Library page showing all papers with title, year, and upload timestamp." |
| 6 | "Lists the papers in relevance order on the left, top retrieved snippets per paper on the right." | "Renders the synthesis with inline citations. Each citation expands inline to show its supporting snippet." |
| 7 | "Filters: by collection (Zotero), by tag (Zotero + user-added), by year, by author." | "Filters: by tag, by year, by author. (Zotero-collection filter deferred with Zotero integration.)" |
| 8 | "RAG Knowledge Base + Paper Library + Concept Linking" (title) | "Library + RAG Explain (and where Concept Linking might fit later)" |

---

## v1 scope — recommended

| Item | Brainstorm | Recommended | Rationale |
|------|-----------|-------------|-----------|
| Persistent paper library (uploads only) | Must | **Must** | Direct from user quote. Foundation for everything else. |
| Chunk + embed every paper | Must | **Must** | Required substrate. |
| Per-card "Explain" using card's source PDF | Must | **Must (headline)** | Directly addresses user's primary stated problem. |
| Library page (list, basic filters, open PDF) | Must | **Must** | Users need to see what's in there. |
| Ask Library page (library-wide RAG) | Must | **Defer to v1.5** | Not in user's quotes. Risks competing with Explain. Validate demand via Explain telemetry first. |
| Zotero import | Must | **Defer to v1.5** | Power-user feature. Local upload covers the stated need. |
| Concept extraction + chips on cards | Nice-to-have | **Defer or cut** | Speculative; high risk of inconsistency and noise. Replace with a "Find related papers" button if anything. |
| "Find related papers about this card" (library-wide retrieval from a card) | (not present) | **Add to v1** | Cheap; reuses the Explain pipeline at library scope; satisfies the "click concepts → linked papers" quote without an extraction step. |
| Citation-first synthesis with validated citations | (part of Flow 2) | **v1.5 with Flow 2** | Goes with Ask Library. |
| Auto-sync from Zotero | Nice-to-have | **v2** | Don't ship until manual import has been used. |
| Reranker | Nice-to-have | **v1.5 if needed** | Add only if Explain quality is measurably bad without it. |
| Inter-paper graph visualization | Nice-to-have | **Cut from roadmap** | No user need. Cost is huge. |

**Net effect:** v1 ships Library + Explain + Find-related, three surfaces with one shared retrieval pipeline. That is a credible 4-6 week scope. The brainstorm's v1 is 10-12 weeks of mostly-unvalidated bets.
