# Critique: R2 — Cycle 2 (post-fix regression review)

Second pass after Cycle 1 fixes (commit `7af2b23`). Four lenses focused on regressions Cycle 1 may have introduced and gaps the first pass missed.

Backend: 262 passed, 82.9% coverage. Frontend: 63 passed. Build clean.

---

## Findings

### 1. The "adversarial" golden queries still achieve 100% recall — the bar still isn't defending retrieval quality

**Category:** Test quality
**Severity:** MEDIUM
**Reviewer:** C (test corpus)
**Introduced by:** Cycle 1 fix for finding #5

**What your code does:**

`tests/rag/golden_corpus.py:281-322` — Cycle 1 added 3 adversarial queries (distractor, intra-paper, paraphrase). The recall@3 bar held at 70% with the new queries. But measured recall is **8/8 = 100%** under the keyword-basis embedding. The new "paraphrase" query:

```python
{
    "query": "What secondary objective trains the model to recognise consecutive sentences?",
    "expected_chunk_id": 6,
}
```

tokenises to `secondary`, `objective`, `trains`, `model`, `recognise`, `consecutive`, `sentences`. Chunk 6 (NSP) tokenises to `next`, `sentence`, `prediction`, `secondary`, `pretraining`, `task`, `bert`, `classifies`, `input`, `sentences`, `appeared`, `consecutively`, `source`, `corpus`. Shared distinctive tokens: `secondary`, `sentences`. That's enough for the bag-of-words sum to overlap.

**What production does instead:**

A truly adversarial paraphrase under bag-of-words would use synonyms with **zero** literal stem overlap, e.g.:

```python
{
    # "auxiliary task" / "predicting adjacent passages" — none of these
    # words appear in chunk 6's text.
    "query": "What auxiliary task involves predicting whether two adjacent passages occurred together?",
    "expected_chunk_id": 6,
}
```

Or test the distractor case with a chunk that shares many keywords but should NOT be the top-1 hit, e.g., add a "negative class" expected_chunk_id that asserts a specific WRONG chunk is NOT in the top-3.

**Why it matters:**

The Cycle 1 fix claim was "adversarial queries defend the 70% bar honestly." In reality, the bar still passes trivially at 100%. A retrieval-quality regression (e.g., someone introduces a bug that flips ASC to DESC on `ce.distance`) would not be caught by this test — only a wiring break would be.

**The improvement:**

Either (a) replace the paraphrase query with one that has zero literal stem overlap with the expected chunk (the corpus chunks need careful inspection for incidental token re-use), or (b) lower the recall bar to 50% and add a query that the keyword embedder is *expected to miss* — so a regression that drops the keyword-embedder's true recall would dip below the bar.

The cleanest fix is (a). It still uses the same chunk/text but a paraphrased query that's adversarial-by-construction. Adding a quick measurement comment near the bar tells the next reader what recall to expect under the current stub.

**Resources:**
- `tests/rag/golden_corpus.py:281-322`
- `RAG-DECISIONS.md` §10 — recall threshold calibration

---

### 2. CitationPanel's "focus the close button on open" effect only fires on first mount, not on chip switch

**Category:** Accessibility / UX
**Severity:** LOW
**Reviewer:** B (frontend regression)
**Introduced by:** Cycle 1 fix for finding #4

**What your code does:**

`frontend/src/pages/review/ExplainPanel.tsx:205-207`:

```tsx
useEffect(() => {
  closeBtnRef.current?.focus();
}, []);
```

The empty dependency array `[]` means this fires only on the FIRST mount of the CitationPanel component. When the user clicks a different chip while the panel is already open, React reconciles the existing CitationPanel instance (no new mount), so the focus-on-open does NOT re-fire. Focus stays on whatever was last focused (often the just-clicked chip).

**What production does instead:**

Either depend on `citation` so the effect re-runs when the citation switches:

```tsx
useEffect(() => {
  closeBtnRef.current?.focus();
}, [citation]);
```

Or pass a `key={citation.chunk_id}` to the CitationPanel from ExplainPanel so React forces a remount on chip change (which also re-runs the empty-deps effect).

**Why it matters:**

The comment claims "Focus the close button on open" — but "on open" really means "on FIRST open." Keyboard users who click a new chip won't have focus moved back to the close button; they have to Tab over to it. Minor accessibility regression vs. the stated design.

**The improvement:**

Add `[citation]` to the deps array, or pass `key={citation.chunk_id}` from the parent. The former is fewer chars and clearer in intent.

**Resources:**
- [WAI-ARIA APG Dialog Pattern](https://www.w3.org/WAI/ARIA/apg/patterns/dialog/) — focus management

---

### 3. The `useEffect([onClose])` deps in CitationPanel cause listeners to re-attach every parent render

**Category:** Performance / Idiom
**Severity:** LOW
**Reviewer:** B (frontend regression)
**Introduced by:** Cycle 1 fix for finding #4

**What your code does:**

`frontend/src/pages/review/ExplainPanel.tsx:179-200` — both effects depend on `onClose`. `onClose` is passed from ExplainPanel as `() => setSelectedCitation(null)` (line 148), an inline arrow function with new identity on every render. So both effects tear down and re-install their `keydown` / `mousedown` listeners on every parent render. Each ExplainPanel parent re-render (which happens whenever `data` or `isPending` changes, or whenever the card editor re-renders) churns the listener.

**What production does instead:**

Either memoise the callback in ExplainPanel:

```tsx
const handleCloseCitation = useCallback(() => setSelectedCitation(null), []);
// ...
<CitationPanel citation={selectedCitation} onClose={handleCloseCitation} />
```

Or store `onClose` in a ref so the effect doesn't need it as a dep:

```tsx
const onCloseRef = useRef(onClose);
onCloseRef.current = onClose;
useEffect(() => {
  const onKey = (e: KeyboardEvent) => {
    if (e.key === 'Escape') onCloseRef.current();
  };
  document.addEventListener('keydown', onKey);
  return () => document.removeEventListener('keydown', onKey);
}, []);
```

**Why it matters:**

Performance-only — no correctness bug. But repeatedly adding/removing document listeners is wasted work, and the pattern leaks into other components. The `useCallback` fix is cheap and idiomatic React.

**The improvement:**

Wrap `setSelectedCitation(null)` in `useCallback` in ExplainPanel. The `[citation]` deps from finding #2 can stay.

---

### 4. ReviewPage pagination loop can spawn up to 49 wasted HTTP requests on session navigation

**Category:** Robustness
**Severity:** LOW
**Reviewer:** B / D (frontend + cross-cutting)
**Introduced by:** Cycle 1 fix for finding #3

**What your code does:**

`frontend/src/pages/ReviewPage.tsx:78-104` — the `queryFn` runs a `for` loop up to 50 pages. TanStack Query v5 will discard the result if the user navigates away (changes `sessionId`), but it does NOT cancel an in-flight `queryFn`. There's no `AbortSignal` plumbed through to `papersApi.list`. So a user who navigates away mid-pagination triggers a string of wasted requests that complete after the user is gone.

**What production does instead:**

TanStack Query v5 supports passing the queryFn an `AbortSignal` via the context argument:

```tsx
queryFn: async ({ signal }) => {
  for (let page = 1; page <= PAPER_BRIDGE_PAGE_CAP; page += 1) {
    const resp = await papersApi.list({ page, page_size: PAGE_SIZE, signal });
    // ...
  }
}
```

`papersApi.list` would forward `signal` to axios so the request is canceled when the user navigates. Each loop iteration after navigation would then throw `AbortError` and the loop exits.

**Why it matters:**

At v1 scale, almost no user has > 200 papers — the loop typically completes in one iteration. But a user who has migrated a 5000-paper Zotero export and rapidly navigates between sessions can fan out request volume to the backend. Worth flagging for v1.5.

**The improvement:**

Plumb `AbortSignal` through `papersApi.list` (axios's `signal` config), use it in the queryFn loop. Logged as v1.5 backend production-delta in the existing comment block.

---

### 5. `_MAX_TOP_K=20` × `PAPER_ID_OVERFETCH_MULTIPLIER=20` exceeds the cap, silently reducing effective multiplier to 10×

**Category:** Robustness
**Severity:** LOW
**Reviewer:** A / D (RAG backend + cross-cutting)
**Introduced by:** Cycle 1 extraction of constants for finding #8

**What your code does:**

`backend/services/rag_service.py:144-147`:

```python
knn_k = (
    top_k * PAPER_ID_OVERFETCH_MULTIPLIER if paper_id is not None else top_k
)
knn_k = min(knn_k, PAPER_ID_OVERFETCH_MAX)
```

With `top_k=20` (the maximum allowed by the route) and `PAPER_ID_OVERFETCH_MULTIPLIER=20`, we compute `400`, then cap at `200`. Effective multiplier becomes **10×** at the upper bound — half of what the constant claims.

**What production does instead:**

Either (a) document the relationship explicitly in the constants block:

```python
# Effective multiplier degrades to PAPER_ID_OVERFETCH_MAX / top_k once
# top_k * MULTIPLIER > MAX. At top_k=20 the effective multiplier is 10×.
```

Or (b) raise `PAPER_ID_OVERFETCH_MAX` to `top_k_max * MULTIPLIER` so the cap never bites at the documented multiplier:

```python
PAPER_ID_OVERFETCH_MAX = 400  # 20 (max top_k) × 20 (multiplier)
```

**Why it matters:**

Pure documentation/clarity issue at v1 scale — even at top_k=20 with multiplier=10×, a typical paper has < 200 chunks, so retrieval still works correctly. But the constant name and the over-fetch test (which uses top_k=3, multiplier=20×, cap not bitten) imply a contract that doesn't hold at the upper bound. A future engineer who reads `PAPER_ID_OVERFETCH_MULTIPLIER = 20` and assumes "we always over-fetch 20×" will be surprised at top_k=20.

**The improvement:**

Add a one-line comment explaining the degradation, or raise the cap to 400 so the multiplier holds across the valid `top_k` range. The cap-raise has zero perf cost at v1 (vec0 KNN is O(N) regardless of k for flat-index).

**Resources:**
- `backend/services/rag_service.py:59-72`
- `backend/api/v1/rag.py:39-40` — `_MAX_TOP_K = 20`

---

### 6. `_format_passage` references `[N]` index that the tightened system prompt now explicitly tells the LLM to ignore

**Category:** Consistency
**Severity:** LOW
**Reviewer:** A (RAG correctness)
**Introduced by:** Cycle 1 fix for finding #2

**What your code does:**

`backend/services/rag_prompts.py:89-109` — `_format_passage` still emits `[N] (chunk_id=K, paper_id=P, page=...) text`. The Cycle 1 prompt tightening (lines 41-66) now contains: "NEVER cite by the bracketed passage index, e.g. `[1]`, `[2]`. The bracketed index is a reading aid for your prose only — it is NOT a valid `chunk_id` value." This is correct, but the `[N]` index now serves no purpose visible from the system prompt — the model is being told it's a "reading aid for prose," but the system prompt doesn't actually instruct the model to USE that reading aid in its prose.

**What production does instead:**

Either (a) drop the `[N]` index entirely from `_format_passage` (since we just told the model not to cite by it), making the passage format `(chunk_id=K, paper_id=P, page=...) text`, or (b) extend the system prompt to say "in your prose answer, you may refer to passages by their bracketed index, e.g. 'as shown in [2], ...', but the JSON `citations.chunk_id` field must use the integer in parentheses."

**Why it matters:**

Inconsistency between prompt and prompt-feeder. A confused LLM may now emit prose that doesn't reference passages at all (because the prompt forbids `[N]` without explaining its prose role) or, worse, may interpret the anti-instruction as "don't reference passages in prose either" and produce dry answers.

**The improvement:**

Option (b) is the safer move — it preserves the prose-friendliness of `[N]` while keeping the JSON `chunk_id` rule unambiguous. Add one sentence to the system prompt:

```
"In your prose `answer`, you MAY refer to passages by their bracketed
index ([1], [2], ...) — that's their purpose. But in the JSON
`citations` list, ONLY use the chunk_id integer from parentheses."
```

**Resources:**
- `backend/services/rag_prompts.py:41-66, 89-109`

---

### 7. No test asserts that `validate_citations` still works correctly after the system-prompt tightening

**Category:** Test coverage
**Severity:** LOW
**Reviewer:** A / D (RAG backend + cross-cutting)
**Introduced by:** Cycle 1 fix for finding #2

**What your code does:**

The Cycle 1 prompt tightening did not change `validate_citations` behavior (it's a pure function over the structured response). But there's no test that says "with the tightened prompt, the validator still accepts the legal-citation case" — the existing `test_query_returns_rag_answer` uses a mocked LLM that emits the right shape, so the prompt-tightening is untested at the integration level.

**What production does instead:**

For a prompt change, add (or update) a test that asserts the prompt string passed to `LLMInterface.generate_structured_output` contains the key tightening text ("NEVER cite by the bracketed passage index"). This is a snapshot-style test — it doesn't verify the LLM's behavior, but it asserts the prompt-builder is shipping what the review demanded.

**Why it matters:**

Without a snapshot/contract test on the prompt, a future refactor that "simplifies" the system prompt could silently remove the anti-instruction. The whole reason finding #2 was MEDIUM rather than LOW is that the model behavior under ambiguous citing is unpredictable; the prompt is the only defense.

**The improvement:**

Add a unit test in `tests/services/test_rag_service.py` or a new `test_rag_prompts.py`:

```python
def test_rag_system_prompt_contains_bracketed_index_anti_instruction():
    from backend.services.rag_prompts import RAG_SYSTEM_PROMPT
    assert "NEVER cite by the bracketed" in RAG_SYSTEM_PROMPT
    assert "chunk_id" in RAG_SYSTEM_PROMPT
```

Brittle but cheap. Pins the contract.

---

## Summary

| # | Finding | Category | Severity | Introduced by | Lens(es) |
|---|---------|----------|----------|---------------|----------|
| 1 | Adversarial golden queries still hit 100% recall — bar undefended | Test quality | MEDIUM | Cycle 1 fix #5 | C |
| 2 | CitationPanel focus-on-open only fires on first mount | Accessibility | LOW | Cycle 1 fix #4 | B |
| 3 | `useEffect([onClose])` causes listener churn each parent render | Performance | LOW | Cycle 1 fix #4 | B |
| 4 | Pagination loop doesn't honor AbortSignal — wasted requests on nav | Robustness | LOW | Cycle 1 fix #3 | B/D |
| 5 | `_MAX_TOP_K × MULTIPLIER` exceeds cap at top_k=20 | Robustness | LOW | Cycle 1 fix #8 | A/D |
| 6 | `_format_passage` `[N]` index is now orphaned by tightened prompt | Consistency | LOW | Cycle 1 fix #2 | A |
| 7 | No snapshot/contract test on the tightened system prompt | Test coverage | LOW | Cycle 1 fix #2 | A/D |

**No HIGH findings.** Cycle 1 did not introduce any correctness regressions; the seven findings are quality-of-implementation concerns.

**Plan for `/critique-fix`:**

- **#1 (MEDIUM)** — strengthen the paraphrase query to true zero-overlap, add a "wrong-chunk" negative-class assertion.
- **#2 (LOW)** — add `[citation]` to focus effect deps.
- **#3 (LOW)** — `useCallback` for `setSelectedCitation(null)` in ExplainPanel.
- **#5 (LOW)** — bump `PAPER_ID_OVERFETCH_MAX` to 400 or add a clarity comment.
- **#6 (LOW)** — extend system prompt to acknowledge `[N]`'s prose role.
- **#7 (LOW)** — add the snapshot test on `RAG_SYSTEM_PROMPT`.

Skip **#4** — the AbortSignal plumbing crosses the api/client.ts boundary and adds surface area; flag as v1.5 backend production-delta (already mentioned in the existing comment).
