# Critique: R2 — RAG core endpoint + Explain affordance

Multi-lens review across four reviewers:

- **A — RAG correctness** (`rag_service.retrieve/generate_answer/query`)
- **B — Citation validation + prompt** (`build_rag_prompt`, validator)
- **C — Frontend correctness + UX** (`ExplainPanel`, `CitationPanel`, `ReviewPage` bridge, `papersApi.list`)
- **D — Golden retrieval + clean_text fix** (`tests/rag/golden_corpus.py`, `pdf_processor.clean_text`)

Findings ranked by learning value. Severity follows the milestone protocol: HIGH = correctness/contract bug that could ship broken; MEDIUM = robustness/clarity gap that production would not accept; LOW = polish.

---

## Findings

### 1. `retrieve()` does not filter chunks by `embedding_status='ready'`

**Category:** Correctness / Robustness
**Severity:** HIGH
**Reviewer:** A (RAG correctness)

**What your code does:**

`backend/services/rag_service.py:149-176` — the SQL `WHERE` clause filters by `user_id` and (optional) `paper_id` but does NOT filter `c.embedding_status = 'ready'`. The `vec0` virtual table holds embedding rows that were successfully inserted, so in the happy path every `chunk_embeddings` row corresponds to a `ready` chunk. But the contract in `paper_service.py:125,165` is that on embedding failure the chunk is marked `failed` and its embedding row may or may not have been inserted — and `backend/db/database.py:168` explicitly calls out that "WHERE embedding MATCH ? AND embedding_status = 'ready'" must be applied POST-MATCH via the JOIN.

```python
WHERE ce.embedding MATCH :qvec AND ce.k = :knn_k
  AND c.user_id = :user_id
  AND (:paper_id IS NULL OR c.paper_id = :paper_id)
```

**What production does instead:**

Add an `embedding_status = 'ready'` predicate to the WHERE clause:

```python
WHERE ce.embedding MATCH :qvec AND ce.k = :knn_k
  AND c.user_id = :user_id
  AND c.embedding_status = 'ready'
  AND (:paper_id IS NULL OR c.paper_id = :paper_id)
```

**Why it matters:**

This is the embedding-lifecycle invariant that the database.py docstring explicitly enumerates and the Foundation gate item #2 ("Sessions vs Papers lifecycle and nullable FK pattern") sets up. Without this filter, `retrieve()` can surface a `pending` or `failed` chunk if either (a) the embedding insert succeeded but the status update failed mid-transaction, (b) a cron backfill is mid-flight, or (c) future code introduces a regression where a chunk is inserted into `chunk_embeddings` without being marked `ready`. The cost of the predicate is one indexed-column scan; the upside is a true invariant.

**The improvement:**

Add `AND c.embedding_status = 'ready'` to the WHERE clause. Add a service-level unit test that seeds two chunks (one `ready`, one `pending`) with both vectors inserted into `chunk_embeddings` and confirms only the `ready` chunk is returned.

**Resources:**
- `backend/db/database.py:168` — explicitly states this filter belongs in the JOIN
- `RAG-DECISIONS.md` §2.2 — embedding lifecycle

---

### 2. The system prompt tells the LLM to cite by `chunk_id`, but the passage list also introduces `[N]` indexes — divided attention risks `[N]`-style citations

**Category:** Correctness / Prompt
**Severity:** MEDIUM
**Reviewer:** B (Citation validation + prompt)

**What your code does:**

`backend/services/rag_prompts.py:89-109` — `_format_passage` renders each passage as `[N] (chunk_id=K, paper_id=P, page=...) <text>`. The leading bracket-N is meant as a referent for the LLM's prose ("as discussed in [2]") while the parenthesised metadata is what should appear in the JSON `citations[*].chunk_id`. The system prompt at lines 41-56 says "Cite only chunk_ids that appear in the Passages list" but doesn't explicitly distinguish the `[N]` index from the `chunk_id`. A model that learned `[1] / [2]` is the citation idiom may emit `chunk_id: 1` (the passage index) rather than `chunk_id: K` (the real id).

**What production does instead:**

Either (a) drop the `[N]` index entirely and present only `(chunk_id=K, ...)`, or (b) tighten the system prompt with an inline example showing what the LLM should and should not emit:

```
Cite ONLY by the `chunk_id` field shown in parentheses (e.g., `chunk_id=42`), NEVER by the bracketed passage index (e.g., `[1]`). The passage index is a reading aid only — it is not a valid citation identifier.
```

**Why it matters:**

The set-membership validator catches the failure (it returns 502 when `chunk_id=1` isn't in the retrieved set, assuming chunk_id=1 isn't coincidentally present), but the experience is "the user clicks Explain, waits 5s, gets `regenerate`, clicks Regenerate, waits 5s, gets another `regenerate`." The CitationHallucinationError is a *defensive* mechanism — the prompt should be unambiguous enough that we don't routinely hit the 502. The implementer's `_format_passage` docstring acknowledges the dry-run evaluation showed two-number format was more reliable, but the production guard is to make the rule explicit in the system prompt, not just rely on format.

**The improvement:**

Tighten the system prompt with an explicit anti-instruction about the bracketed index, or remove the `[N]` index from `_format_passage` (since the prose can refer to "the passage about X" instead). Recommend tightening the prompt first — the `[N]` index does help models that emit prose like "as shown in [2]"; we just need to make sure the JSON output side stays clean.

**Resources:**
- `SURVEY-rag-citations.md` §Axis A1 — citation emission patterns
- `backend/services/rag_prompts.py:89-109` — `_format_passage` source

---

### 3. Card→Paper bridge silently fails when the user has more than 200 papers

**Category:** Robustness / UX
**Severity:** MEDIUM
**Reviewer:** C (Frontend correctness + UX)

**What your code does:**

`frontend/src/pages/ReviewPage.tsx:69-87` — the `linkedPaperId` query fetches `papersApi.list({page: 1, page_size: 200})` and finds the matching `source_session_id`. If the user has 201+ papers and the matching one is on page 2, the Find fails silently, `paperId` stays null, and ExplainPanel falls back to cross-library scope (`top_k=3` across all papers instead of the single source paper). The user has no indication that this happened — Explain just retrieves chunks from arbitrary papers.

**What production does instead:**

Backend `GET /papers?source_session_id=:id` filter that returns the single matching paper directly. The implementer already flagged this in the task description ("Worth a dedicated `GET /papers?source_session_id=…` endpoint"). Until then, the frontend should at least paginate when the search fails — or surface a banner.

**Why it matters:**

The implementer flagged this as fragile bit #2 in the task brief. With the current keyword-basis golden corpus this manifests as "Explain on a card from paper 47 returns chunks from paper 12" — i.e. an apparently grounded answer pulled from the wrong paper. The citation-hallucination guard does not catch this case because the chunks ARE retrieved (they're just from the wrong scope). The 200-paper soft limit gets reached faster than you'd think — Zotero exports of >200 papers ship in R1.5+.

**The improvement:**

Two options:
- **Now (frontend-only):** loop pages until either match is found or last page is reached, with a hard cap (say 10 pages = 2000 papers) and a banner if the cap is hit.
- **Eventually (backend):** add `source_session_id` to the `papersApi.list` query params. This is `O(1)` server-side.

Either way, add a frontend test that documents the current behaviour (and any planned change) so it doesn't regress unnoticed.

**Resources:**
- Implementer's flagged fragile bit #2 in the task brief
- `backend/api/v1/papers.py` — the list endpoint

---

### 4. CitationPanel has no Escape-key dismissal and no click-outside dismissal

**Category:** Accessibility / UX
**Severity:** MEDIUM
**Reviewer:** C (Frontend correctness + UX)

**What your code does:**

`frontend/src/pages/review/ExplainPanel.tsx:166-203` — the `CitationPanel` uses `role="dialog"` and `aria-label="Citation details"`. It has a close button (×) but no Escape-key handler and no click-outside handler. WAI-ARIA APG for non-modal dialogs strongly recommends both Escape dismissal and a way to dismiss without keyboard focus on the close button.

**What production does instead:**

Wire an `useEffect`-based document-level `keydown` listener for `Escape` while the panel is open, and either an outside-click handler or a transparent backdrop element with `onClick={onClose}`. Pattern:

```tsx
useEffect(() => {
  const onKey = (e: KeyboardEvent) => {
    if (e.key === 'Escape') onClose();
  };
  document.addEventListener('keydown', onKey);
  return () => document.removeEventListener('keydown', onKey);
}, [onClose]);
```

**Why it matters:**

The chip-click pattern is intuitive but the dismissal path is a dead-end for keyboard users who can't see/locate the × button quickly. WAI-ARIA dialog patterns explicitly list Escape as a required dismissal affordance for non-modal dialogs.

**The improvement:**

Add the `useEffect` + `useRef` to focus the close button on open, the Escape listener for dismissal, and an outside-click handler (or backdrop) for pointer-based dismissal.

**Resources:**
- [WAI-ARIA APG: Dialog (Modal) Pattern](https://www.w3.org/WAI/ARIA/apg/patterns/dialog-modal/)
- React docs on the [keyboard event pattern](https://react.dev/reference/react-dom/components/common#react-event-object)

---

### 5. Golden corpus keyword-basis embedding is trivially passable (100% recall@3) and doesn't defend the 70% bar adversarially

**Category:** Test quality
**Severity:** MEDIUM
**Reviewer:** D (Golden retrieval test)

**What your code does:**

`tests/rag/golden_corpus.py:69-90` — the embedding sums L2-normalised keyword-basis vectors. Each query in `GOLDEN_QUERIES` shares ≥ 2 distinctive keywords with its expected chunk (e.g., "multi-head attention" → chunk 1 mentions "multi-head attention", "transformers" + "positional encodings" → chunk 2 mentions both). The result is that recall@3 hits 100% trivially. The recall test (`tests/rag/test_retrieval_golden.py:99-132`) "passes" but doesn't actually exercise the 70% threshold — any one of the queries could be answered by an even simpler one-keyword overlap.

**What production does instead:**

An adversarial golden corpus would:
- Include **distractor chunks** that share keywords with multiple queries (e.g., a chunk about "attention" in a vision-transformer paper shouldn't get prioritised over the matching transformer chunk)
- Include **negative-class queries** where the expected chunk requires resolving an ambiguity (e.g., a query about "BERT pretraining objective" where two chunks mention pretraining but only one mentions the masked language modeling objective)
- Include at least one **paraphrase query** that uses zero exact keyword overlap (e.g., "How does BERT learn from unlabelled text?" → chunk 5 about masked LM)

**Why it matters:**

The user's 70% recall@3 bar is meant to be a lower bound that the retrieval pipeline must clear. With a trivial corpus, the bar is "the wire works" — the bar that matters (recall under realistic semantic overlap, paraphrase, and distractor pressure) isn't tested. When real embeddings replace the keyword stub, the 70% target may be silently too easy or too hard. The implementer already flagged this as fragile bit #3 in the task brief.

**The improvement:**

Add 3-5 adversarial queries:
- 1 paraphrase (zero keyword overlap)
- 1 multi-paper ambiguous query (where the right chunk needs the right paper context)
- 1 distractor query (where a "close" wrong chunk should not be in top-3)

Recalibrate the threshold (down to 60% if the harder corpus shows real numbers there; up to 80% if the wiring is robust enough).

**Resources:**
- `RAG-DECISIONS.md` §10 — recall threshold calibration
- `SURVEY-rag-embedding-index.md` — benchmark methodology

---

### 6. `import re as _re` inside `clean_text` is a code smell

**Category:** Idiom
**Severity:** LOW
**Reviewer:** D (clean_text)

**What your code does:**

`modules/pdf_processor.py:146` — `import re as _re` happens inside the `clean_text` method body. The implementer's task brief explicitly flagged this as deliberate ("done to avoid widening module-level imports; reviewers may want to lift it").

**What production does instead:**

Lift the import to module scope:

```python
import re  # at top of module, after the other stdlib imports
```

There is no namespace-collision concern (the file doesn't import anything else named `re`), and the local-aliased-to-`_re` form is non-idiomatic — Python convention is to put all stdlib imports at the top of the file.

**Why it matters:**

Code-smell flag for future readers — when someone else extends `clean_text` and needs another `re.split` call, they'll either re-import inside the method or be confused why `re` is local. Module-level imports also run once at import time, while in-function imports run on every call (negligible perf, but worth noting).

**The improvement:**

Lift to module scope. Drop the `as _re` alias.

---

### 7. `validate_citations` does not surface "missing required field" (e.g., chunk_id absent) as a hallucination

**Category:** Robustness
**Severity:** LOW
**Reviewer:** B (Citation validation)

**What your code does:**

`backend/services/rag_service.py:209-225` — when a citation entry is missing the `chunk_id` field entirely (`citation.get("chunk_id")` returns `None`), the validator returns `-1` as the "bad id". The 502 detail then reads "LLM emitted citations with chunk_ids not in retrieved set: [-1]; legal ids were [...]". This works defensively but is harder for the operator to debug — they see `-1` and have to know it's a sentinel for "field missing".

**What production does instead:**

Treat structural failures (missing fields, wrong type) as a separate error class from set-membership failures. E.g.:

```python
class CitationStructureError(Exception):
    """A citation didn't have the required fields."""
```

Route handler maps to 502 with a different `detail` string ("LLM returned a citation missing required fields").

**Why it matters:**

The current behaviour is correct (the 502 fires, the client retries), but the debug log message reads ambiguously. For a system that includes a citation-hallucination dashboard or alerting, distinguishing "wrong id" from "missing field" matters.

**The improvement:**

Refactor `validate_citations` to return a `tuple[list[int], list[str]]` of (bad_ids, structural_errors), or introduce a richer return type. Update `query()` to raise the appropriate exception class. Update the route to map each class to its own detail message.

**Resources:**
- `RAG-DECISIONS.md` §2.3 — citation validation policy

---

### 8. The 20x over-fetch multiplier for paper_id filter is a magic number without a guardrail test

**Category:** Robustness
**Severity:** LOW
**Reviewer:** A (RAG correctness)

**What your code does:**

`backend/services/rag_service.py:142-143` — when a `paper_id` filter is set, `retrieve()` fetches `top_k * 20` (capped at 200) from vec0 and then filters down. The 20x is a hardcoded magic number. The docstring says "calibrate against the golden corpus if it changes" but no test asserts that 20x is sufficient for any paper.

**What production does instead:**

(a) Make the multiplier a module-level constant: `_PAPER_ID_OVERFETCH_MULTIPLIER = 20` with a doc-comment explaining the calibration logic. (b) Add a test that creates a paper with N chunks, all at known distance, and confirms that asking for `top_k=k` (with `paper_id` set, the paper having fewer chunks than `k*20`) returns exactly `min(k, N)` chunks even when the same vector space has 10× as many distractor chunks in other papers.

**Why it matters:**

At v1 scale (≤ 50K chunks), the multiplier is irrelevant — every paper is small enough that we always get the right chunks. At 100K+ chunks split across 1000+ papers (a Zotero export-of-Zotero use case), a single paper's chunks may be at distances 200-300 in the global ranking, and `top_k * 20 = 60` cap excludes them. The test makes the boundary explicit.

**The improvement:**

Extract the magic number to a named constant. Add a test that exercises the paper_id case with deliberately distant chunks to confirm the over-fetch is sufficient.

**Resources:**
- Implementer's flagged fragile bit #1 in the task brief

---

### 9. The `ExplainPanel` regenerate button doesn't reset the `selectedCitation` state on error

**Category:** UX
**Severity:** LOW
**Reviewer:** C (Frontend correctness + UX)

**What your code does:**

`frontend/src/pages/review/ExplainPanel.tsx:74-77` — `handleRegenerate` does `setSelectedCitation(null)` then `askRag()`. But if `askRag` resolves to a new `data` payload that doesn't contain the previously-selected citation (e.g., the LLM emitted different citations on retry), the panel state is fine. However, if the regenerate fails, the panel shows the error banner but the (already-cleared) `selectedCitation` cannot be re-opened from a now-stale chip set. Minor — user can scroll up and click the new chip — but worth noting.

**What production does instead:**

The current behaviour is acceptable. Could be improved by debouncing the regenerate button or showing a "Retrying..." chip that disables the data display until the new response lands. Worth flagging for R3 streaming.

**Why it matters:**

Tiny UX corner case. Not a bug per se. Logged here for completeness.

**The improvement:**

No action required for R2; revisit in R3 when streaming adds intermediate states.

---

## Summary

| # | Finding | Category | Severity | Lens(es) |
|---|---------|----------|----------|----------|
| 1 | `retrieve()` does not filter by `embedding_status='ready'` | Correctness | HIGH | A |
| 2 | System prompt does not disambiguate `[N]` from `chunk_id` | Prompt | MEDIUM | B |
| 3 | Card→Paper bridge silently fails past 200 papers | Robustness/UX | MEDIUM | C |
| 4 | CitationPanel has no Escape/click-outside dismissal | Accessibility | MEDIUM | C |
| 5 | Golden corpus is trivially passable | Test quality | MEDIUM | D |
| 6 | `import re as _re` inside `clean_text` | Idiom | LOW | D |
| 7 | `validate_citations` conflates structure vs. set-membership errors | Robustness | LOW | B |
| 8 | 20x over-fetch multiplier is a magic number, no guardrail test | Robustness | LOW | A |
| 9 | Regenerate doesn't fully reset citation selection state | UX | LOW | C |

**Plan for `/critique-fix`:**

- **#1 (HIGH)** — add `embedding_status='ready'` filter + test
- **#2 (MEDIUM)** — tighten system prompt
- **#3 (MEDIUM)** — frontend pagination loop with cap
- **#4 (MEDIUM)** — Escape + outside-click in CitationPanel
- **#5 (MEDIUM)** — add 3 adversarial queries to golden corpus
- **#6 (LOW)** — lift `re` import to module scope
- **#8 (LOW)** — extract magic number, add over-fetch test

Skip #7 (the current error message is acceptable for v1; refactor adds surface area without behavioral change) and #9 (no action required).
