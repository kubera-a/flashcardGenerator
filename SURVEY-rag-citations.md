# SURVEY — RAG Citation-Grounding Patterns

## Summary

For V1 of flashcardGenerator's RAG layer (Flow 1 per-card Explain and Flow 2 Ask Library), the recommendation is **A1 — structured-output JSON with a `citations` array, validated server-side against the retrieved chunk set**. Inline-markdown citations (A2) are streamable but parse-fragile and let citation hallucination through; Anthropic's native Citations API (A3) is the most reliable option *for Anthropic-only* generation but is incompatible with OpenAI and incompatible with structured outputs in the same call, which breaks V2's dual-provider abstraction. The trigger for upgrading to a hybrid (A1 + opportunistic A3 when provider=Anthropic) is the first user-reported "citation pointed at a passage that didn't say that" — at that point, swap the Anthropic path to native citations and keep A1 as the OpenAI fallback.

---

## Axis A — Citation Emission Pattern

### A1 — Structured JSON with citations array

The LLM is prompted (and constrained, via OpenAI `response_format` or Anthropic prompted-JSON) to emit:

```json
{
  "answer": "Multi-head attention runs N attention computations in parallel...",
  "citations": [
    {"chunk_id": "c-123", "paper_id": "p-7", "page": 3,
     "quote": "We employ h=8 parallel attention layers..."},
    {"chunk_id": "c-128", "paper_id": "p-7", "page": 4,
     "quote": "..."}
  ]
}
```

The prompt presents retrieved chunks each tagged with their `chunk_id`, and instructs the model to only cite IDs it actually used.

**Strengths.**
- Citation IDs map 1:1 to retrieved chunks → trivial set-membership validation (reject if `cited_id ∉ retrieved_ids`).
- Frontend gets a clean array; rendering is a `.map()`.
- Quotes inside the citation enable surface-level grounding check (server can fuzzy-match `quote` against the chunk's text).
- Provider-agnostic: works on Claude (prompted JSON or `output_config.format` when not using A3), GPT-4o (`response_format: json_schema, strict: true`).

**Weaknesses.**
- JSON streams are not human-readable until parsed; needs `partial-json-parser` (TS/Py) to render the `answer` field incrementally, or a two-phase stream (text first, citations as final SSE event).
- The model can still emit *generic* citations: a chunk_id that's in the retrieved set but doesn't actually support the claim it's pinned to (semantic hallucination, distinct from set-membership hallucination).
- OpenAI strict-mode JSON costs latency on first emission (schema-compile pass).

### A2 — Inline markdown citations with post-hoc validation

The LLM emits prose with citation markers:

```
Multi-head attention runs N attention computations in parallel [c-123, p.3].
Each head learns a different representation [c-128, p.4].
```

The server post-processes by regex-matching `[c-NNN, p.M]` against the retrieved chunk metadata.

**Strengths.**
- Streams natively — citations appear inline as prose flows.
- No JSON parsing on frontend; the markdown renderer can rewrite `[c-123, p.3]` into a clickable chip.
- Matches academic citation style users recognize.
- Provider-agnostic at the prompt level.

**Weaknesses.**
- **Marker schema drift**: the LLM will sometimes emit `[Vaswani et al., 2017, p.3]`, `[ibid., p.4]`, `[3]`, or `[c-123]` without `p.N`. Regex must be defensive.
- **Set-membership validation is post-hoc**: invalid citations stream to the user before the server can flag them. UI must support retroactive marker stripping or warning insertion — a poor UX for streaming.
- **Semantic hallucination unchanged** from A1: a marker that resolves to a valid chunk may still be pinned to the wrong claim.
- Hardest mode: nested citations, lists with citations, citations across paragraph boundaries — all need parser care.

### A3 — Anthropic's native Citations API

Verified at https://platform.claude.com/docs/en/build-with-claude/citations (the docs redirect from `docs.anthropic.com/en/docs/build-with-claude/citations`).

Documents are passed as `type: "document"` content blocks with `citations: {"enabled": true}`. For chunk-level granularity, use the **custom content document** variant — no further chunking is done, and each block becomes a citable unit:

```python
{
  "type": "document",
  "source": {
    "type": "content",
    "content": [
      {"type": "text", "text": "<chunk c-123 body>"},
      {"type": "text", "text": "<chunk c-128 body>"},
    ],
  },
  "title": "Attention Is All You Need (p-7)",
  "context": "{\"paper_id\":\"p-7\",\"chunk_ids\":[\"c-123\",\"c-128\"]}",
  "citations": {"enabled": True},
}
```

The response is a list of text blocks; cited blocks carry a `citations` array. For custom content, each citation has type `content_block_location` with `document_index`, `start_block_index`, `end_block_index`, `cited_text`, and `document_title`. Mapping `document_index` + `start_block_index` back to our `chunk_id` is a deterministic lookup using the order we passed.

**Strengths.**
- `cited_text` is verbatim from the source — guaranteed to exist in the document (the API extracts it from the input, not from the model's generation).
- `cited_text` does **not** count toward output tokens — citation density is free.
- Eval reported "significantly more likely to cite the most relevant quotes" vs. prompt-based.
- Streams natively via `citations_delta` SSE events interleaved with `text_delta` (each citation attaches to the current text block).
- Available on all active Claude models except Haiku 3 — including `claude-opus-4-7`.

**Weaknesses.**
- **Incompatible with structured outputs in the same call** — using `output_config.format` plus `citations: {enabled: true}` returns HTTP 400. This means A3 cannot be combined with strict-JSON enforcement of the answer; if you need an "answer" field plus citations, the answer comes out as interleaved text blocks, not a single JSON envelope.
- **Anthropic-only.** OpenAI has no equivalent. The dual-provider abstraction (`LLMInterface`) must either return citations through different shapes per provider (leaks into the interface) or normalize both into a common shape (which means re-implementing A3's output as our own A1-shaped array on the way out — losing the cited_text token discount but keeping the verbatim quote).
- **`document_index` is per-call, not stable across calls** — must be resolved against the document list of *that* request.
- Sentence-level chunking on PDFs is automatic, which conflicts with our M1 chunker; **custom content blocks are the right path** to preserve our `chunk_id` schema.

---

## Axis B — Validation Pipeline per Option

A three-tier validator per response:

| Tier | Check | Fail mode |
|---|---|---|
| T1 | Citation ID ∈ retrieved set | Hard reject — strip citation, log |
| T2 | Page (or block index) ∈ paper's known range | Hard reject — same as T1 |
| T3 | Cosine(claim sentence, cited chunk) > τ (e.g., 0.55) | Soft warning — render with caution badge |

### A1 — validation
- **T1**: Post-stream, parse JSON; for each `citations[i].chunk_id`, check membership in retrieved-set. **Fail-fast**: drop the citation from the array before returning to client.
- **T2**: Same JSON parse; check `page ∈ [paper.min_page, paper.max_page]`.
- **T3**: Sentence-split `answer`, embed each sentence, cosine vs. the cited chunk's embedding. Below threshold → flag in response metadata (`citations[i].confidence: "low"`); UI renders an orange dot on the chip. Caveat: recent research (arXiv 2512.15068) shows embedding-based hallucination detection fails on adversarial hallucinations — treat this as a low-confidence soft signal, not a gate.

Validation runs **after** full JSON is parsed; doesn't need to inspect streaming chunks. Cleanest pipeline.

### A2 — validation
- **T1**: Regex `\[([^\]]+),\s*p\.\s*(\d+)\]` over the streamed text. Each match: lookup. Problem: **the citation has already been streamed to the client**. Options:
  - Buffer the stream, validate at chunk-boundary, then forward (kills streaming UX).
  - Stream live, then send a "citations_revised" SSE event at end with corrections; UI must re-render. Possible but messy.
- **T2**: Same regex match validates page range. Same buffering problem.
- **T3**: Sentence-split the streamed prose; correlate each `[..., p.N]` with the sentence it terminates; embed and compare. Soft warning only.

Validation cost: regex parsing of streaming text + reconciliation with already-rendered UI. **Hardest to make non-glitchy.**

### A3 — validation
- **T1 is unnecessary**: the API guarantees `cited_text` is a verbatim slice of the document passed in. The only failure mode here is "we passed the wrong document," which is a server-side bug we control.
- **T2**: For custom content, `start_block_index` must map to a known `chunk_id` in our request — guaranteed if the document list was built from our retrieved chunks.
- **T3**: Same semantic check as A1/A2; soft warning. Useful even with A3 because the *model* can still misattribute — cite chunk B for a claim that chunk B doesn't directly support, even though chunk B is in the request.

Validation runs cleanly per `citations_delta` event during streaming.

---

## Axis C — Frontend Rendering

Per CRITIQUE-brainstorm-product-ux.md (HIGH-2 failure-modes section), trust is the value proposition — verifiability must be one click away.

| Option | Trust signal | Density | Right for |
|---|---|---|---|
| **Inline chips** with hover/click → passage popover | High (verify at point of claim) | Medium (chips inline with prose) | Flow 1 Explain (200-word answer) |
| **Footnotes** at answer bottom, numbered | Medium (verify but scan back-and-forth) | Low (clean prose) | Long Flow 2 Ask answers |
| **Side-panel passage view** | Highest (full context visible) | Highest screen use | Flow 2 power-user mode |

**Recommendation across all three Axis-A options**: inline chips for Flow 1, hybrid inline-numbered + bottom footnotes list for Flow 2 (Perplexity pattern — numbered superscripts that scroll-anchor to a Sources section).

A3's interleaved text-block output maps cleanly to inline chips: each cited text block becomes a chip-wrapped span. A1's JSON gives you complete freedom — the frontend chooses inline vs. footnotes from the same payload.

---

## Axis D — Streaming Compatibility

| Pattern | Streamable? | First-token UX | End-of-stream finalization |
|---|---|---|---|
| **A1 JSON** | Yes, with care | 300-600ms (waits for `"answer":"` to begin) | Citations finalize at end (most natural pattern: stream `answer` field as text via partial-json-parser, emit `citations` array as a final SSE event) |
| **A2 inline** | Yes, naturally | 200-400ms (prose flows immediately) | No finalization needed — but post-hoc validation may revise rendered text |
| **A3 native** | Yes, natively | 200-400ms (`text_delta` flows immediately) | `citations_delta` events interleave during stream; no final event needed |

The prior survey's recommendation on streaming protocol (Survey 2 — assumed SSE) composes cleanly with all three. The simplest end-to-end:

1. Server endpoint emits SSE.
2. **A1 hybrid**: stream the answer body as text frames (use `partial-json-parser` server-side to extract `answer` field incrementally), then a single `event: citations` frame with the validated array, then `event: done`.
3. **A2**: stream raw text frames; client renders markdown live; server sends an `event: citations_meta` at end with validation results to upgrade chips with confidence badges.
4. **A3**: pass Anthropic's SSE stream through verbatim, normalized into our app's SSE shape (one `text` frame per `content_block_delta`, one `citation` frame per `citations_delta`).

The two-phase A1 pattern (text body + final citations frame) is the **simplest defensible end-to-end** and the recommended V1 wire protocol.

---

## Axis E — Dual-Provider Compatibility

V1 retains both `OpenAIProvider` and `AnthropicProvider` per `LLMInterface`'s post-M2 design.

| Pattern | OpenAI path | Anthropic path | Interface contamination |
|---|---|---|---|
| **A1** | `response_format: {type: "json_schema", strict: true}` with the citations schema. Reliable on `gpt-4o-2024-08-06+`. | Prompted JSON, validated server-side. Anthropic 4.x is reliable but not 100% schema-strict. | None — interface returns the same `{answer, citations}` dict. |
| **A2** | Plain prompt → markdown. | Plain prompt → markdown. | None — interface returns a string + post-parsed metadata. |
| **A3** | **Not available.** Must fall back to A1 or A2. | Native API call shape (documents + citations: enabled). | High — Anthropic returns interleaved text blocks; OpenAI returns a single string. Interface must normalize both into a common shape, which means re-shaping A3's output into A1-form anyway. |

**Embedding/generation mix-and-match.** V2 BRAINSTORM specifies `text-embedding-3-small` (OpenAI) for embeddings. If generation uses Anthropic + A3, the data flow is:

```
PDF → text → chunks → OpenAI embed → pgvector
                  ↓
   query → OpenAI embed → kNN → top-k chunks
                                     ↓
                  Anthropic Messages API (docs=chunks, citations enabled)
                                     ↓
                              answer + citations
```

No data-flow weirdness — embedding and generation are decoupled stages. The only subtle constraint: the `chunk_id` schema must round-trip through Anthropic's `document_index` + `start_block_index` resolution. Solution: pass chunks in a deterministic order and keep an in-memory `chunk_id_by_index` map per request.

**If the user switches generation provider to OpenAI** while keeping embeddings on OpenAI: A3 is unreachable, so the system must fall back to A1 (or A2). The dual-provider abstraction therefore must implement A1 anyway as the **lowest common denominator** — making A3 always an *opportunistic upgrade* layered on top, never the primary path.

---

## Recommendation

**V1: Adopt A1 (structured JSON with citations array) as the primary pattern across both providers.** Rationale: it is the only option that (1) works uniformly across OpenAI and Anthropic without contaminating the `LLMInterface`, (2) validates set-membership trivially and fail-fast before the citation ever reaches the client, (3) produces a clean payload that maps to both inline-chip (Flow 1) and footnote (Flow 2) renderings without backend changes, and (4) is the pattern Tensorlake recommends in production and that most RAG frameworks (LlamaIndex `CitationQueryEngine`, Pydantic-AI's source-tracking) converge on. The cost is a streaming-protocol decision (text frames + final citations frame, via partial-json-parser server-side), which is a small one-time engineering task.

**Fallback / opportunistic upgrade.** Add an `AnthropicCitationsProvider` adapter that uses A3 *only when* `provider == "anthropic"` AND `output_config.format` is not requested in the same call. This adapter must normalize Anthropic's `content_block_location` citations into the same `{chunk_id, paper_id, page, quote}` shape that A1 returns. **Trigger to enable this path**: the first user-confirmed semantic hallucination (citation points at a valid chunk that doesn't support the claim). A3's verbatim-quote guarantee + Anthropic's eval-confirmed citation quality is worth the per-provider branch at that point.

**Do not adopt A2.** Streaming-friendly but post-hoc revision of rendered citations is a worse UX than a 300-600ms delay to first token, and the validation pipeline is the hardest of the three to make non-glitchy.

---

## Sources

- Anthropic Citations API documentation (verified). URL: https://platform.claude.com/docs/en/build-with-claude/citations (canonical; old `docs.anthropic.com/en/docs/build-with-claude/citations` 301-redirects here). Confirms: `citations: {"enabled": true}` per-document, three document types (plain text / PDF / custom content), streaming via `citations_delta` events interleaved with `text_delta`, all active models except Haiku 3 support it (including `claude-opus-4-7`), `cited_text` is free of output tokens, and **incompatible with structured outputs** (`output_config.format`) in the same call (HTTP 400).
- Simon Willison, "Anthropic's new Citations API" (Jan 24, 2025). https://simonw.substack.com/p/anthropics-new-citations-api — discusses the streaming-text abstraction break and the deterministic-quoting precedent.
- Tensorlake blog, "Citation-Aware RAG: Fine-Grained Citations in Retrieval and Response Synthesis." https://www.tensorlake.ai/blog/rag-citations — recommends hybrid inline anchor + structured metadata (their approach is a variant of A1).
- ZipTie, "How Perplexity AI Answers Work: Retrieval, Ranking, and Citation Pipeline." https://ziptie.dev/blog/how-perplexity-ai-answers-work/ — Perplexity uses inline-numbered citations with pre-generation grounding; 37% error rate from Columbia Journalism Review confirms post-hoc validation is necessary regardless of pattern.
- LlamaIndex `CitationQueryEngine` docs. https://developers.llamaindex.ai/python/framework-api-reference/query_engine/citation/ — exemplar of A1-style source-node tracking through the framework.
- OpenAI Structured Outputs guide. https://developers.openai.com/api/docs/guides/structured-outputs — `response_format: {type: "json_schema", strict: true}` GA on `gpt-4o-2024-08-06+`; 100% schema adherence on evals. Confirms A1 is reliable on OpenAI.
- partial-json-parser (JS + Python). https://github.com/promplate/partial-json-parser-js — the streaming-JSON utility required to render A1's `answer` field incrementally.
- RAGAS Faithfulness metric. https://docs.ragas.io/en/stable/concepts/metrics/available_metrics/faithfulness/ — definition of the semantic-grounding check used in T3 of the validation pipeline.
- "The Semantic Illusion" arXiv 2512.15068 — embedding-based hallucination detection has 100% false-positive rate on adversarial hallucinations; T3 cosine check is a soft signal only.
- CRITIQUE-brainstorm-product-ux.md (this repo) HIGH-2 — failure-modes are absent from the brainstorm's flow descriptions; hallucinated citations are the explicit risk driving this survey.
- BRAINSTORM-V2.md lines 188-208 — process notes specifying Survey 3 (this document) as a prerequisite for `/decompose`.
