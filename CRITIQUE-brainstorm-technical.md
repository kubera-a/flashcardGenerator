# Technical-Feasibility Critique — BRAINSTORM.md (RAG + Library + Concepts)

> Lens: **technical feasibility**. Reviewed against the existing Python 3.12 +
> FastAPI + SQLAlchemy + SQLite codebase, the prior `SURVEY.md`, and primary
> sources (sqlite-vec benchmarks, Zotero API docs, GROBID specs, FastAPI/SSE
> docs). Date: 2026-05-11.

## TL;DR (3 sentences)

The "RAG-over-uploaded-PDF" half of v1 (Flow 1 + Flow 2 against a small
corpus) is technically feasible and largely a clean extension of the existing
SURVEY's stack — but the brainstorm conflates that low-risk path with two
much harder subsystems (Zotero-at-scale ingestion and library-wide concept
extraction) that it casually drops into "must" scope. As written, v1 is
**not** shippable in a sane timeline (4-8 weeks) without descoping: the
100K-chunk corpus the brainstorm implies pushes sqlite-vec at the upper
end of its flat-search envelope, GROBID-grade citation extraction is a
separate JVM service the brainstorm never names, and the streaming RAG
path collides with the project's own `_RETRY_LLM` decorator at
`modules/llm_interface.py:53-68`. Strip Zotero, concept extraction, and
inter-paper linking back to v1.5; keep the unified vector + chunk schema
but ship only Flows 1 and 2 against user-uploaded PDFs first.

---

## Findings (ranked by severity)

### CRITICAL

#### C1 — `_RETRY_LLM` is incompatible with streaming and the brainstorm doesn't mention it

**Severity:** Critical
**Evidence:** Brainstorm §"Integration": "We may add a `stream_generate`
variant for streaming RAG answers" — single sentence, no design. Existing
`_RETRY_LLM` decorator at `modules/llm_interface.py:53-68` wraps a function
that *returns* a string after the SDK call completes. The wrapped methods
(`_call_anthropic`, `_call_openai`) call `response.content[0].text` —
buffered, not streamed.

**Reasoning:** Tenacity's `@retry` decorator catches exceptions from the
decorated callable; it can only retry when the function returns or raises
before yielding. Once you switch to a streaming SDK call
(`client.messages.stream(...)` or OpenAI `stream=True`), the function
returns an iterator immediately. Retry can no longer cover token-mid-stream
failures — once the first SSE event has been flushed to the client, you
cannot transparently retry the LLM call. The brainstorm treats streaming
as a trivial decorator addition; in practice it's a separate code path
that needs (a) pre-stream retry around the initial connection, (b)
in-stream error surfacing to the client (e.g., emit an SSE `error` event),
(c) a decision on whether to fail-loud or fail-soft mid-stream. None of
this is in the brainstorm.

**Recommended change:** Add a non-decorator pattern: a thin `_with_retry`
helper that retries up to attempt-N around the *connection establishment*
of the stream (catching `APIConnectionError` / `RateLimitError` *before*
the first chunk is yielded), then propagates mid-stream errors as terminal
SSE `error` frames consumed by the React client. Document this as the
"once-bytes-flushed-no-retry" contract. Reference Anthropic SDK's
`client.messages.stream(...)` context manager (returns a `MessageStream`
that yields events; the `with` block's `__enter__` is where retry must
apply).

#### C2 — "Hundreds of papers × 500 chunks/paper = 100K chunks" silently breaks the SURVEY's flat-KNN assumption

**Severity:** Critical
**Evidence:** Brainstorm uses Zotero libraries as the marquee scale signal
("dozens to hundreds of papers over time") and projects to "all the user's
documents". The prior `SURVEY.md` §5.2 is explicit: "below ~5K-10K vectors,
flat search is the right answer. Above that, the index-build, index-maintain,
and index-tune costs exceed the query-time savings". A 200-paper Zotero
library at 500 chunks/paper = 100K vectors, **10×** that threshold. Public
sqlite-vec benchmarks (Garcia, 2024) at 100K vectors show: 1536-dim
float vectors query in **~105ms**; 3072-dim at **~214ms**; 1024/768/384-dim
all below 75ms; only bit-quantized 3072-dim is 11ms. ([Source: alexgarcia.xyz/blog/2024/sqlite-vec-stable-release](https://alexgarcia.xyz/blog/2024/sqlite-vec-stable-release/index.html))

**Reasoning:** The brainstorm inherits the SURVEY's recommendation
(`text-embedding-3-small` truncated to 512 dims) without re-running the math
for the corpus 10× bigger than the SURVEY's scope. At 512-dim and 100K
chunks, sqlite-vec is probably in the 25-50ms range (interpolating between
the 384 and 768 benchmark points), which is fine. But sqlite-vec is
brute-force only — it does not have ANN indexes today (vec0 virtual table
is a flat scan with optional `KNN(k)` syntax). Scale beyond 100K and the
latency grows linearly. The brainstorm casually waves at "thousands of cards"
without addressing what "library of papers" actually means at scale.

**Recommended change:** Either (a) define an explicit per-user corpus
ceiling for v1 (say, "≤50K chunks per user; ≥50K triggers a deferred
index migration"), or (b) start with binary-quantized embeddings from day
one — sqlite-vec bit vectors at 3072-dim hit 11ms at 100K. The cost is
~5-10% recall loss; usable for retrieval as a rough first-pass, then
re-rank with the full vector. The brainstorm should commit to one of
these as a *v1 axis decision*, not "we'll see".

#### C3 — Concept extraction at 100K chunks is the silent cost driver

**Severity:** Critical
**Evidence:** Brainstorm §"Axis 5" lists 4 options. Option 1 (LLM-prompted
extraction per chunk) is presented with no cost estimate. A back-of-envelope:
100K chunks × ~500 tokens each × $0.30/M input + $1.20/M output (Sonnet
4.5 pricing) × 1 extraction call each = **~$30 in input tokens + ~$15 in
output tokens = ~$45 per user library on initial ingestion**. That's
defensible — but the brainstorm hides it. Option 2 (spaCy + UMLS) is
**biomedical-only** ([source: UMLS is the Unified Medical Language System,
NIH/NLM](https://www.nlm.nih.gov/research/umls/index.html)) — for a CS-paper
library it has near-zero coverage and the brainstorm asserts otherwise.
Option 3 (embedding-clustering) needs HDBSCAN or k-means; at 100K rows this
is one-shot and re-clusters become expensive (k-means with k=200 over 100K
× 512-dim points: ~30-90s per re-run).

**Reasoning:** The brainstorm presents 4 options as if they're roughly
comparable. They aren't. Option 1 scales linearly with corpus and cost-money;
Option 2 is wrong-domain; Option 3 needs a clustering pass plus a labeling
pass and doesn't update gracefully when new papers arrive (you have to
re-cluster, re-label, and reconcile concept IDs); Option 4 (taxonomy) needs
a taxonomy source the brainstorm never names — for CS, ACM CCS is real
but stale on fast-moving topics (no "Mamba", no "Mixture of Experts").

**Recommended change:** Pick **Option 1 with a chunk-cap** for v1 ("extract
concepts only when chunks are read by the user's retrieve path; back-fill
lazily; cap initial extraction at top-10-chunks-per-paper"). Defer
inter-paper linking to v1.5. Drop Options 2-4 from the survey altogether
unless the user provides a defensible domain taxonomy. The brainstorm is
inviting a survey that compares incommensurable options.

---

### HIGH

#### H1 — GROBID is a 4-8GB JVM service; the brainstorm makes citation extraction sound free

**Severity:** High
**Evidence:** Brainstorm §"Axis 5", inter-paper linking: "Citation-mediated
(parse references from the paper's bibliography → link to other papers in
the library if present)" — no implementation specified. The de-facto open
tool is GROBID. Per the GROBID docs, the **full Docker image is ~8GB**
(deep-learning models + embeddings); the **CRF-only lightweight image is
smaller but cannot extract citations accurately** ([source: GROBID docs](https://grobid.readthedocs.io/en/latest/Grobid-docker/)). Processing
1000 PDFs consumes 7-10GB of RAM. The project's current `docker-compose.yml`
has *one* Python service.

**Reasoning:** The brainstorm's "citation-mediated linking" is one
sentence; implementing it cheaply means adding a JVM service to the
compose file — a 10x deployment-footprint increase. The
`SURVEY.md` constraint that motivates the entire SQLite-co-located
architecture ("no new infra service") would be violated. Cheaper
alternatives (regex-based reference extraction, anystyle.io, refextract
from CERN) all degrade accuracy materially on real-world papers.

**Recommended change:** Drop citation-mediated linking from v1 outright.
If inter-paper linking is shipped at all in v1, use *concept-mediated*
only (re-use Concept Service output). Citation extraction is a v2 feature
with its own roadmap.

#### H2 — `text-embedding-3-small` truncated to 512 is borderline for natural-language RAG queries

**Severity:** High
**Evidence:** Brainstorm Axis 2 defers to the SURVEY: "Decision is to reuse
that survey's conclusion." SURVEY §3.1 lists `text-embedding-3-small` at
MTEB ~62, `text-embedding-3-large` at ~64, voyage-3.5 at ~67. SURVEY §10.1
recommends `text-embedding-3-small` *truncated to 512 dims via Matryoshka*.
That truncation was justified for **the card-dedupe use case** (short,
similar text). The brainstorm's Flow 2 ("What are the major post-training
techniques for LLMs?") is a different distribution — longer, more
abstract natural-language queries against academic-paper passages with
domain jargon.

**Reasoning:** Matryoshka truncation to 512 dims loses ~1-3% MTEB points
on retrieval — small but non-zero, and concentrated on the long-query end
of the distribution. For a RAG demo where the user types "what's the
difference between RLHF and DPO?" against papers that may not use those
exact words, recall can suffer measurably. The SURVEY's recommendation
optimized for a different problem and the brainstorm shouldn't carry it
forward unexamined.

**Recommended change:** v1 should use the **full 1536-dim** `text-embedding-3-small`
vectors (not 512-truncated) for RAG queries. Storage cost goes from
~30 MB to ~60 MB per 10K chunks — still trivial. If the project later
needs both — card-dedupe at 512 dim *and* RAG at 1536 dim — store both
in separate `vec0` virtual tables. The brainstorm should also explicitly
flag Voyage `voyage-3.5` as a v1.5 swap target (better MTEB, free tier
covers the corpus).

#### H3 — Zotero auth/sync mechanics are hand-waved in three different places

**Severity:** High
**Evidence:** Brainstorm §"Axis 6": "Zotero Web API directly (REST + API
key per user; requires user to generate one in their Zotero settings)."
Brainstorm Flow 4: "Sync: re-pull from Zotero on demand or on a schedule;
new items are auto-chunked." Open question #5: "sync a single collection,
all collections, only items with a specific tag?"

The Zotero Web API ([docs](https://www.zotero.org/support/dev/web_api/v3/basics)):
- **No published rate-limit numbers.** Recommendation: ≤4 concurrent requests; respect `Backoff` and `Retry-After` headers; expect 429 responses.
- **No webhooks.** Sync is poll-only — clients must compare `Last-Modified-Version` against stored state and pull diffs.
- **Attachments** via `GET /users/<userID>/items/<itemKey>/file`. For users with WebDAV/Dropbox/OneDrive storage, the latest file may be at the storage backend — **not at Zotero servers**. The API may return a redirect to user storage with its own auth flow.
- **API key scopes** are per-library (user library, group library) and per-permission (read, write, notes, files). A single API key can be scoped to ≤1 library; multi-library users need multi-key handling.

**Reasoning:** The brainstorm treats Zotero as a uniform read-only API.
In reality: (a) sync correctness requires version-vector bookkeeping, not
just timestamps; (b) the WebDAV/external-storage path means some users'
PDFs are unfetchable through Zotero; (c) rate limits are dynamic and
adversarial — a bulk-import of a 500-paper library needs to expect 429s
mid-pull and resume; (d) there's no push notification, so "schedule"
becomes "poll every N minutes" with cost-per-user implications.

**Recommended change:** v1 should explicitly: (i) handle `Backoff` and
`Retry-After` headers in a tenacity-style retry policy (mirror the
`_RETRY_LLM` pattern); (ii) ship one-shot manual sync only — no scheduled
poll in v1; (iii) gracefully degrade when an attachment is on user
WebDAV storage that requires separate auth (download what we can, surface
"metadata-only" for the rest); (iv) document the per-library API-key
limit and require the user to provide one key per library they want
synced. The brainstorm makes all four invisible.

#### H4 — No latency budget for Flow 1 ("Explain this card")

**Severity:** High
**Evidence:** Process notes §"Latency budget for the per-card 'Explain'"
mentions the issue but doesn't commit. Flow 1 description says "streams
a 200-word explanation back."

**Reasoning:** Realistic breakdown for "Explain":
- sqlite-vec top-3 retrieval over 10K chunks at 512-dim: **2-5 ms** (per SURVEY).
- sqlite-vec same query at 100K chunks: **25-50 ms** (per benchmarks).
- Re-rank top-20 with cross-encoder (if used): **50-200 ms** local, **200-500 ms** hosted.
- Prompt build + token encode: **<5 ms**.
- LLM time-to-first-token (Anthropic Sonnet, 5K input tokens of retrieved context): **800-1500 ms** typical, up to 3s in tail.
- Streaming the rest (200 words ≈ 250 tokens at ~50 tok/s for Sonnet): **5 s**.

So a realistic budget for *time-to-first-token* (the latency the user
actually feels) is **1-2 seconds**. The brainstorm should commit. With
streaming, the *full answer* latency of 5-7 seconds is fine because the
user sees tokens land continuously.

**Recommended change:** Pin a budget: **TTFT ≤ 2s, p95 ≤ 3s** for Flow 1.
No reranker in v1 (per Open Question #2 — the answer is no, defer).
Retrieval k=3 (not 5 or 10) to keep prompt size down. If TTFT regresses
above 2s during dev, drop the LLM call and just show the top retrieved
passages — fall back to "browse retrieved chunks" UX.

---

### MEDIUM

#### M1 — Multilingual: SURVEY assumes English-only; brainstorm assumes Zotero brings in mixed languages

**Severity:** Medium
**Evidence:** SURVEY §3.1, 6.5: `text-embedding-3-small` is "multilingual"
per OpenAI but English-tuned in practice. Brainstorm doesn't address
language explicitly. Academic libraries via Zotero routinely contain
non-English papers (ML papers from Chinese labs, EU regulatory PDFs,
etc.).

**Reasoning:** `text-embedding-3-small` will handle multilingual content
*adequately* for retrieval — but for cross-lingual queries (English query
against a Chinese paper's abstract) it's notably weaker than dedicated
multilingual models (Cohere `embed-multilingual-v3.0`, BGE-M3). The
brainstorm should commit on whether v1 supports cross-lingual retrieval
at all.

**Recommended change:** v1 supports same-language retrieval only (English
query → English papers). Add a Cohere/BGE-M3 swap as a documented v1.5
path. The Open Question #1 in the brainstorm covers this only obliquely.

#### M2 — Existing chunking is *fixed-character-size 12K*, not token-aware

**Severity:** Medium
**Evidence:** `config/settings.py:128` — `CHUNK_SIZE = 12000` (characters).
`modules/pdf_processor.py:154-176` — paragraph-grouped chunks bounded by
character count. Brainstorm Axis 1 lists fixed-size at "512 tokens, 50-token
overlap" — a completely different unit.

**Reasoning:** The brainstorm proposes new chunking strategies but does
not address that the existing pipeline already chunks at a different unit
and granularity. For RAG retrieval, 512-token windows are standard;
12K-char chunks (~3K tokens) are too large — they bloat the LLM prompt,
reduce retrieval precision, and waste cache space. Reusing existing
`pdf_processor` output for RAG would be wrong.

**Recommended change:** RAG chunking is a **net-new pipeline**, not a
reuse. Acknowledge this. Build a `KnowledgeService.chunk(paper)` that
runs *after* the existing `pdf_processor` extracts text — re-chunk to
token-aware 512-token windows with 50-token overlap. Use `tiktoken` (for
OpenAI embeddings) or anthropic's tokenizer to make the count exact.

#### M3 — `user_id` columns: take a position (Open Question #6)

**Severity:** Medium
**Evidence:** Open Question #6: "do we design the schema with `user_id`
columns now?" SURVEY §6.3 already recommended this for `Card`: "Adding a
`user_id INTEGER NOT NULL DEFAULT 1` column to `Card`".

**Reasoning:** The cost of adding `user_id INTEGER NOT NULL DEFAULT 1`
to four new tables now is one column per table — zero behavioral impact,
trivial space. The cost of adding it *later*, after the schema is
populated, is (a) a migration that touches every table, (b) backfilling
existing rows, (c) refactoring every query to add the filter, (d) the
`sqlite-vec` virtual table needs particular care because metadata columns
are first-class but partition columns require recreate-and-copy. Plus
the SURVEY already committed to this for `Card`; inconsistency between
existing and new tables would itself be a tax.

**Recommended change:** **Yes, add `user_id INTEGER NOT NULL DEFAULT 1`
to every new table from day one (Paper, Chunk, Concept, etc.).** Mirror
the SURVEY's stance. Add a `WHERE user_id = :uid` filter to every query
helper. Document the convention in `ARCHITECTURE.md`. It's free now and
expensive later.

#### M4 — Native-PDF (Anthropic) path leaves chunking ambiguous

**Severity:** Medium
**Evidence:** Existing `LLMInterface.generate_from_pdf` at
`modules/llm_interface.py:414-468` sends the PDF *natively* to Anthropic
without chunking. Brainstorm Axis 1 lists "Page-as-chunk for native-PDF
Anthropic path" as an option — but only for chunking, not retrieval.
You cannot retrieve from an un-embedded native-PDF call.

**Reasoning:** The brainstorm conflates two pipelines. Card generation
(M2 in NEXT-STEPS) sends the PDF natively. RAG needs the PDF *extracted
and chunked* to embed. v1 must implement an extract-and-chunk pipeline
that runs *in addition to*, not instead of, native-PDF card gen. The
brainstorm's "Integration" section incorrectly implies these are the
same pipeline.

**Recommended change:** Spell out two parallel ingestion paths in the
schema: `paper.extracted_text` (for chunking + embedding) and the
existing native-PDF passthrough (for card gen). Document that the
extracted-text path uses PyMuPDF (already in deps; see `pyproject.toml`)
or pdfminer.six (already in deps). No new deps needed.

---

### LOW

#### L1 — Reranker decision: no for v1 is the right answer

**Severity:** Low (just commit to it)
**Evidence:** Brainstorm Axis 3, Open Question #2.
**Reasoning:** At <50K chunks per user, dense retrieval with `text-embedding-3-small`
is already at ~62 MTEB recall@10. A cross-encoder reranker adds 200-500ms
of latency for a 5-10% recall@1 lift. Not worth it given the latency
budget. Defer.

#### L2 — Polling vs. SSE vs. WebSocket for streaming (Open Question #3)

**Severity:** Low
**Evidence:** Open Question #3.
**Reasoning:** SSE via `EventSourceResponse` is the standard pattern for
unidirectional LLM streaming and is what every Anthropic/OpenAI tutorial
uses with FastAPI. WebSocket is overkill (full duplex, more state).
Polling is wrong for streaming. SSE works through standard CORS and is
trivially proxyable.

**Recommended change:** Commit to SSE. Use `sse-starlette`'s
`EventSourceResponse` ([docs](https://fastapi.tiangolo.com/tutorial/server-sent-events/)).
Match the streaming protocol to Anthropic SDK's event types (`message_start`,
`content_block_delta`, `message_delta`, `message_stop`) so the React side
gets a structured stream, not a token-blob.

#### L3 — Inter-paper graph view is v2, not v1.5

**Severity:** Low
**Evidence:** Nice-to-have list: "Inter-paper visualization (graph view
of concept connections)."
**Reasoning:** Graph rendering at 100s of nodes is fine; graph layout
is fine; the engineering cost is small. But it depends on concepts being
high-quality, which depends on the concept-extraction work (C3). If C3
is descoped, graph-view is dependent and should fall to v2.

---

## What's structurally sound

These bits hold up under scrutiny:

1. **Reusing the existing `LLMInterface` for the RAG generation step.** The
   provider abstraction at `modules/llm_interface.py:162-187` already
   handles both Anthropic and OpenAI; bolt a new method on. The
   prompt-evolution + retry patterns are reusable.
2. **`sqlite-vec` as the storage layer.** The decision to extend the
   existing `cards.db` file is correct: one transaction, one backup, no
   new service. The SURVEY's reasoning at §4.2 carries over.
3. **Paper as a long-lived entity separate from Session.** The brainstorm's
   instinct that the new Paper schema should not be subordinate to
   Session is right: Sessions are ephemeral (one card-gen run), papers
   accumulate. The `papers ↔ sessions` relationship should be many-to-many
   (a paper can seed many sessions over time).
4. **Reusing existing `pdf_service` for the upload path.** The library
   upload endpoint can be a thin wrapper that calls the existing
   PDF-handling code. Avoids duplication.
5. **Schema sketch from the SURVEY (`embedding_status`, `embedding_model`,
   `embedding_model_version`)** — the brainstorm should adopt this for
   the new `chunks` table verbatim. Embedding drift (SURVEY risk #1) is
   real and the SURVEY already solved it.
6. **Adopting a Knowledge Service / Concept Service / Zotero Adapter
   tri-modular split.** The boundaries are clean. Each module has one
   reason to change.

---

## Hidden engineering (things the brainstorm makes look easy that aren't)

1. **Streaming + retry composition** (see C1). This is a real architectural
   wrinkle, not a one-decorator job.
2. **Zotero pagination + diff-sync** (see H3). 500-paper libraries are
   common in academia; pagination is 25-100 items per request; full sync
   is many requests; you must persist `Last-Modified-Version` and resume
   on 429.
3. **Re-embedding on card edits** (SURVEY risk #2). The brainstorm's
   "Concept Service extracts concepts from cards and chunks" — when a
   card front/back is edited, both its embedding AND its extracted
   concepts AND its links to papers go stale. This is a cascading
   invalidation chain. The brainstorm doesn't say.
4. **PDF figures + equations** (paper-specific). Academic PDFs are
   multi-column with embedded LaTeX and equation images. PyMuPDF
   handles single-column flowing text OK but mangles math symbols and
   loses superscripts/subscripts. For a "what's multi-head attention"
   passage where the formula is the answer, this matters. Mitigation
   (vision-language model parsing, GROBID's full image, or `marker-pdf` /
   `docling`) is non-trivial and the brainstorm doesn't budget for it.
5. **Citation parsing** (see H1). Even if you skip GROBID, intra-paper
   citation handling (`[12]` references inside the body text) needs
   resolution back to the bibliography section. Naïve chunking will
   split `[12]` from its bibliography entry, breaking citation context
   for the LLM.
6. **`sqlite-vec` extension loading in tests.** The extension must be
   loaded into each test SQLite connection (`conn.enable_load_extension(True);
   conn.load_extension('sqlite_vec')`). SURVEY §11 calls this out; the
   brainstorm should adopt the test-fixture pattern from day one.
7. **Multi-paper retrieval scoring.** For Flow 2 ("Ask Library"), the
   top-K chunks need to be (a) deduplicated by paper for the "grouped by
   source" UI, (b) max-marginal-relevance reranked so 5 chunks from one
   paper don't dominate. This is a real algorithm choice the brainstorm
   doesn't name.

---

## Per-axis verdict

| Axis | Defensible v1 choice | Why |
|---|---|---|
| **Axis 1 — Chunking** | **Semantic chunking by section/paragraph, fallback to fixed 512-token + 50-token overlap.** | Pure fixed-size destroys multi-column academic-paper structure; pure semantic over-relies on the PDF parser exposing structure. Hybrid is what the recent literature converges on ([ICNLSP 2025 chunking paradigm](https://aclanthology.org/2025.icnlsp-1.15.pdf)). Page-as-chunk is wrong for retrieval (chunks too coarse). Late chunking needs long-context embedding models we don't have. Hierarchical is great but v1.5. |
| **Axis 2 — Embedding** | **`text-embedding-3-small` at full 1536 dims (NOT 512-truncated)** for v1; document Voyage `voyage-3.5` as v1.5 swap. | SURVEY's 512-dim truncation was right for card dedupe; wrong for RAG queries (H2). Full 1536 still fits comfortably in sqlite-vec at this scale. Multilingual is a separate v1.5 decision. |
| **Axis 3 — Retrieval** | **Pure dense KNN; no reranker.** | At <50K chunks and 1536-dim, dense retrieval recall is sufficient. Reranker is +200-500ms latency for +5% recall. Defer. (L1.) |
| **Axis 4 — Generation** | **Simple RAG (retrieve → stuff → stream).** | Citation-first sounds nice but is two prompts and a validator; defer. Query decomposition is v2. Simple RAG with prompt-level "cite the page numbers" instructions is 80% of the value. |
| **Axis 5 — Concept extraction** | **Pre-extract per chunk at retrieval time, lazy + cached.** | Of the 4 options, only LLM-prompted at-chunk is general enough. Defer inter-paper linking entirely to v1.5 (C3 + H1). |
| **Axis 6 — Zotero** | **Web API + manual sync only; no scheduled poll.** | Local API needs the desktop app running. Better-BibTeX is a fallback, not primary. Scheduled sync introduces polling cost without webhook support (H3). |
| **Axis 7 — UI** | **Flow 1: inline expansion below the card. Flow 2: standalone page. Flow 3: defer (no concept chips in v1).** | Modal/side-panel for Flow 1 disrupts the review flow; inline is honest. Standalone page for Flow 2 keeps the AskLibrary UX out of the per-card cognitive budget. Flow 3 dies with the concept work. |

---

## What v1 should actually deliver

Strip the brainstorm's "Must" list:

| In v1 | Out of v1 |
|---|---|
| Upload PDFs into persistent library | Zotero sync (v1.5) |
| Chunk + embed every paper (1536-dim, semantic+fixed hybrid) | Concept extraction (v1.5) |
| "Ask Library" page (Flow 2) with citations | Inter-paper linking (v2) |
| "Explain this card" affordance (Flow 1) with TTFT≤2s budget | Auto-sync / scheduled poll (v1.5) |
| Library page showing papers (uploads only) | Reranker (defer) |
| `user_id` column on every new table | Citation extraction / GROBID (v2) |
| `sqlite-vec` schema with `embedding_status`, `embedding_model`, `embedding_model_version` | Concept-chip linking (v1.5+) |
| SSE streaming for both flows | Graph visualization (v2) |

This is shippable in ~4-6 focused weeks. The brainstorm-as-written is a
3-month roadmap masquerading as a v1.

---

## Sources

- sqlite-vec benchmarks: [Garcia, "Introducing sqlite-vec v0.1.0"](https://alexgarcia.xyz/blog/2024/sqlite-vec-stable-release/index.html)
- Zotero API: [Web API v3 basics](https://www.zotero.org/support/dev/web_api/v3/basics), [file upload/download](https://www.zotero.org/support/dev/web_api/v3/file_upload)
- GROBID: [Docker docs](https://grobid.readthedocs.io/en/latest/Grobid-docker/)
- FastAPI SSE: [Server-Sent Events tutorial](https://fastapi.tiangolo.com/tutorial/server-sent-events/)
- Academic chunking: [ICNLSP 2025 — Recursive Semantic for RAG Optimization](https://aclanthology.org/2025.icnlsp-1.15.pdf), [Synergistic multi-stage RAG with GROBID](https://www.sciencedirect.com/science/article/pii/S294971912500055X)
- Local context: existing `_RETRY_LLM` at `modules/llm_interface.py:53-68`; existing chunking at `modules/pdf_processor.py:154-176`; existing config at `config/settings.py:128`.
