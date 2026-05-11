# Critique: R1 — Paper ingestion + Library page (Cycle 1)

**Diff:** `feature/rag-r0-pre-work..feature/rag-r1-ingestion`
**Reviewer set:** 4 lenses synthesized — Backend correctness (BC), API design (AD), Frontend test quality + UX (FE), Schema + invariants (SI).
**Output convention:** severity = critical / high / medium / low. "Cycle 1" calibration; deferred-but-documented items rank lower than silent correctness bugs.

## Findings (ranked by severity)

---

### Finding #1 — `Paper.source` enum drift: schema/decisions/code disagree

**Severity:** High
**Category:** Schema integrity (SI) — flagged by implementer (#4)
**Reviewer:** SI, BC, AD

**What the code does:**

- `RAG-DECISIONS.md` §3 documents the enum as `'upload' | 'bib' | 'zotero' (v1.5)` — three values, with `zotero` reserved.
- `backend/db/models.py:229` comment matches: `# 'upload' | 'bib' | 'zotero' (v1.5)`.
- `backend/services/paper_service.py:240` writes `source="manual"` for the JSON-body path (`create_paper_from_metadata`).
- `backend/db/schemas.py:418` — `PaperCreate.source: str = "manual"` (the default).
- `frontend/src/pages/LibraryPage.tsx:75` — `SourceBadge` colors include `'manual'`, and the filter `<select>` on line ~360 lists `<option value="manual">Manual</option>`.
- `list_papers` docstring (`paper_service.py:264`) further says `'upload' | 'bib' | 'manual'` — drifting from the model docstring.

There are now **two different `source` enums** in the codebase:
1. RAG-DECISIONS + Paper model: `{upload, bib, zotero}`
2. Pydantic schema + frontend + JSON-body code path: `{upload, bib, manual}`

**Why it matters:**

- Data-integrity bug-in-waiting: a future `CheckConstraint` (or v1.5 enum migration) added against the documented set will fail on rows already written with `source='manual'`.
- Frontend's source filter dropdown offers "Manual" but the backend service code that ingests via the JSON branch is the *only* writer of `manual` — and that branch is barely exposed in the UI today (LibraryPage doesn't post JSON metadata). So the dropdown has a real user-facing option that, in practice, won't match anything unless someone hits the API directly.
- `zotero` (the actual reserved label) is missing from the frontend dropdown.

The implementer flagged this as #4 and shipped it anyway. It's higher severity than they rated because it's two-way drift (code adds `manual`; UI offers `manual`; spec says `zotero`).

**The improvement (Cycle 2 fix candidate):**

Pick one source-of-truth and align all sites. The cheapest fix is to formalize what's *actually shipped* and update the spec — change `RAG-DECISIONS.md` §3 and `Paper.source` docstring to say `'upload' | 'bib' | 'manual'` (deferring `zotero` to v1.5). Then add a `CheckConstraint` on `papers.source` matching the same set, in a follow-up R-anywhere migration. Concretely:

1. Replace the source-enum doctring in `backend/db/models.py:229` and `RAG-DECISIONS.md` §3 with `'upload' | 'bib' | 'manual' (zotero deferred to v1.5)`.
2. Update `paper_service.py:264` docstring to match.
3. Make `PaperCreate.source` a proper `Literal["upload","bib","manual"]` (or `Enum`) so Pydantic rejects typos at the boundary.
4. Either drop `manual` from the frontend filter (since users can't currently produce a manual row through the UI) or add a UI affordance that hits `papersApi.createFromMetadata`.

**Resources:**
- [Pydantic `Literal` type](https://docs.pydantic.dev/latest/api/standard_library_types/#typingliteral) for compile-time enforcement
- SQLite `CHECK` constraint syntax — same pattern already used for `chunks.embedding_status`

---

### Finding #2 — `.bib` multi-entry POST silently drops all-but-the-first paper from response

**Severity:** High
**Category:** API design / UX (AD) — flagged by implementer (#2)
**Reviewer:** AD, BC

**What the code does:**

`backend/api/v1/papers.py:65-69` (`_handle_file_upload`):

```python
papers = paper_service.create_paper_from_bib(db, bib_text)
...
return _paper_to_response(db, papers[0])   # only the first!
```

The `response_model=PaperResponse` (singular) forces a one-shape return. A 50-entry Zotero export creates 50 Paper rows in the database (correctly), but the HTTP response shape lies: client sees one Paper and thinks the import was a single-entry success.

The test `test_upload_bib_creates_metadata_only_papers` (tests/api/test_papers.py:172-184) even *asserts the right number of rows in the DB* but doesn't assert what the response surfaces — so this drift is locked into the test suite.

**Why it matters:**

- The frontend `LibraryPage` invalidates the `papers` query on success (`onSuccess: invalidateQueries`), so it'll re-fetch and show all rows. So the *visible* UX is OK today.
- But: any non-LibraryPage client (curl, scripting, future SDK) gets a misleading response. The contract published in OpenAPI is "POST returns one Paper" — true for the single-entry case, false for multi-entry. That's worse than no contract.
- `bibtexparser` will happily produce 100+ entries from a real Zotero export. The client's "Add BibTeX" textarea has no entry-count cap, so a power user can produce exactly this case.

**The improvement:**

Two viable approaches, pick one:

**Approach A — Polymorphic response (recommended):**

Change the `.bib` branch to return a `PaperBibUploadResponse`:

```python
class PaperBibUploadResponse(BaseModel):
    items: list[PaperResponse]
    total: int
    parse_warnings: list[str] = []  # entries without title, etc.
```

And use `response_model=Union[PaperResponse, PaperBibUploadResponse]` on the POST route. Update the frontend `uploadBib` mutation handler to handle the multi-entry shape (currently it just invalidates the list — that already works, so the handler change is small).

**Approach B — Split the route:**

Add a dedicated `POST /api/v1/papers/bib` for multipart `.bib` uploads with the list response shape. The unified `POST /` keeps singular-only behavior (PDFs + JSON metadata). The dual-shape rationale in the route docstring would shift: `.bib` is recognized but redirects (`307`) to `/bib`. This is heavier but cleaner.

Either approach also needs `test_upload_bib_creates_metadata_only_papers` to assert the response surface (not just DB state).

**Resources:**
- [FastAPI response model with `Union`](https://fastapi.tiangolo.com/tutorial/extra-models/#union-or-anyof)
- [Pydantic discriminated unions](https://docs.pydantic.dev/latest/concepts/unions/#discriminated-unions) for tagged response shapes

---

### Finding #3 — `embedding_status` lifecycle: 'pending' is dead state in current code

**Severity:** Medium-high
**Category:** Robustness / Invariants (SI, BC)
**Reviewer:** SI, BC

**What the code does:**

`Chunk.embedding_status` declares three states with a `CheckConstraint`: `'pending' | 'ready' | 'failed'`.

Trace the *writers* of each state:

- `pending`: `paper_service.py:151` (initial chunk creation) and the column default.
- `ready`: `paper_service.py:108` — only after a successful `embed()`.
- `failed`: `paper_service.py:98` — in the `except` branch.

But `_embed_and_store_chunks` is called *synchronously*, in the same request, immediately after the chunks are written. So between commits, status is transiently `pending` for ~milliseconds. The "pending" state's documented purpose (per `RAG-DECISIONS.md` §2.2: *"`'pending'` until embeddings are written"*) implies a backfill-cron model — but R1 ships no cron, no API to re-trigger embeddings, and no UI to show pending rows distinctly from failed ones.

In other words: **post-R1, a chunk with `embedding_status='pending'` is the result of a server crash mid-ingest**, not a legitimate intermediate state. The schema models a workflow that the code doesn't implement.

Two real consequences:
1. **No recovery path.** If `_embed_and_store_chunks` throws *before* the `except` (e.g. process killed during `EmbeddingInterface(...)` construction), chunks stay `pending` forever with no operator action available. Compare to `'failed'`: at least documented as the breadcrumb for backfill.
2. **The retrieval layer (R2) will need a decision.** When ranking chunks, do you include `pending` rows (no embedding exists yet) or skip them? Today, the answer is "skip" because there's no `chunk_embeddings` row to KNN-match against. But the *Paper* shows non-zero `chunks_count` and zero `ready+pending+failed` totals, which is a third inconsistency.

**Atomicity check (more important):**

`paper_service.py:107-115` — the loop that inserts vectors AND flips status:

```python
for chunk, vec in zip(chunks, vectors, strict=True):
    db.execute(text("INSERT INTO chunk_embeddings(...)"), {...})
    chunk.embedding_status = "ready"
db.commit()
```

This is partly-atomic-by-accident: the ORM dirty-tracks the status flip, but the raw INSERT statements run immediately. If `db.execute` succeeds for chunk 1 but the *next* iteration's INSERT raises (e.g. duplicate `chunk_id` somehow), we have:
- chunk 1's `chunk_embeddings` row inserted, status flipped in ORM cache.
- chunk 2's INSERT failed → exception propagates → `_embed_and_store_chunks` doesn't catch it (the try-block only wraps `EmbeddingInterface(...)` and `embed(texts)`, not the storage loop).
- No `except` → the route's outer `try` is also absent → bubbles to 500.
- Status flip on chunk 1 never commits → chunk 1 has a row in `chunk_embeddings` but `embedding_status='pending'`.

This is a real inconsistency window. Vanishingly small, but the assertion in the `_embed_and_store_chunks` docstring — *"partial failures don't leave the DB in an inconsistent state"* — is technically false.

**The improvement:**

Three things:

1. **Move the storage loop inside the try/except** that already exists in `_embed_and_store_chunks`. On any storage failure, mark all chunks `failed` symmetric to the embedding-failure path. Simple change:

```python
try:
    embed_client = EmbeddingInterface(provider="openai")
    vectors = embed_client.embed(texts)
    for chunk, vec in zip(chunks, vectors, strict=True):
        db.execute(text("INSERT INTO chunk_embeddings..."), {...})
        chunk.embedding_status = "ready"
except Exception as exc:
    logger.exception(...)
    for c in chunks:
        c.embedding_status = "failed"
    db.rollback()  # discard partial vec0 inserts
    db.commit()    # commit the failed status
    return
db.commit()
```

(Note `db.rollback()` before re-committing the status flip — flushes any partial inserts.)

2. **Document the "pending implies crash" semantics.** The `Chunk.embedding_status` docstring currently implies pending is normal; it should say "post-R1, pending indicates server crashed mid-ingest — operator must DELETE/re-upload".

3. **Add a test** for the partial-storage-failure scenario (mock `db.execute` to raise on second call). This is the kind of bug that survives because nobody asserts it.

**Resources:**
- [SQLAlchemy session.rollback semantics](https://docs.sqlalchemy.org/en/20/orm/session_transaction.html) — what gets discarded when

---

### Finding #4 — N+1 query in `_paper_to_response` confirmed; document the bound

**Severity:** Medium
**Category:** Performance (BC) — flagged by implementer (#1)
**Reviewer:** BC, AD

**What the code does:**

`backend/api/v1/papers.py:78-94`:

```python
def _paper_to_response(db: Session, paper: Paper) -> dict[str, Any]:
    chunks = list(paper.chunks or [])   # lazy-load triggers SELECT
    ...
    summary = _EmbeddingStatusSummary()
    for c in chunks:
        if c.embedding_status == "ready": summary.ready += 1
        ...
```

For `GET /papers/` with `page_size=20` and 100 chunks/paper average: 1 query for the page + 20 lazy-load queries = 21 queries. Each lazy load drags ~100 rows into memory just to count three buckets.

**Why it matters:**

- The implementer flagged this as "deferred — acceptable for v1." That's fine in isolation, but the relevant question is: *is it deferred correctly*? Two issues:
  - The deferral is documented in a code comment but not in `RAG-DECISIONS.md` §production-deltas (the canonical place per the project's discipline).
  - There's no measurement — the comment claims "the N+1 cost is acceptable for v1" without a number. At 100 papers × 200 chunks/paper, the page-1 list call moves ~20K rows through SQLAlchemy on every request.
- Page-N (N>1) makes this *worse*: same 21 queries, on the same papers (no covering index gets hit twice; SQLite's page cache helps).

**The improvement:**

Two-stage fix:

1. **R1.x (no schema change):** Replace the lazy-load + Python loop with a single `GROUP BY` aggregation query:

```python
def _build_chunk_summaries(db: Session, paper_ids: list[int]) -> dict[int, dict]:
    rows = db.execute(
        text(
            "SELECT paper_id, embedding_status, COUNT(*) AS n "
            "FROM chunks WHERE paper_id IN :ids "
            "GROUP BY paper_id, embedding_status"
        ).bindparams(bindparam("ids", expanding=True)),
        {"ids": paper_ids},
    ).fetchall()
    out: dict[int, dict] = {pid: {"pending":0,"ready":0,"failed":0,"total":0} for pid in paper_ids}
    for paper_id, status, n in rows:
        out[paper_id][status] = n
        out[paper_id]["total"] += n
    return out
```

Then `list_papers_endpoint` calls this once, passes per-paper summaries into a slimmer `_paper_to_response(paper, summary)`. Two queries total: the page + the GROUP BY. SQLite's query planner picks up the `paper_id` index automatically.

2. **R2-future:** If chunk counts get large (10K papers × 1K chunks), materialize `chunks_count` + `ready/pending/failed` as columns on `papers` and maintain via INSERT/UPDATE triggers. Not now.

If the team prefers to *keep* the deferred posture, formalize it:
- Add an entry to `RAG-DECISIONS.md` §production-deltas under "R1 lazy-load summary".
- Add `# TODO(production-deltas: list_papers N+1)` to `_paper_to_response` so grep finds it.

**Resources:**
- [SQLAlchemy `selectinload` / `joinedload`](https://docs.sqlalchemy.org/en/20/orm/queryguide/relationships.html#selectin-eager-loading) — same problem solved by ORM-level eager loading, but `GROUP BY` is cheaper for this aggregate
- [SQLite `EXPLAIN QUERY PLAN`](https://www.sqlite.org/eqp.html) — to verify the right index gets used

---

### Finding #5 — Test `db_engine` fixture drift risk between `init_db()` and `conftest.py`

**Severity:** Medium
**Category:** Test infrastructure (SI) — flagged by implementer (#5)
**Reviewer:** SI

**What the code does:**

`tests/conftest.py:67-94` — the `db_engine` fixture hand-rolls the `chunk_embeddings` virtual table and the `trg_chunks_delete_embeddings` trigger. The production source-of-truth lives in `backend/db/database.py:175-208` (`_chunk_embeddings_ddl` + `_CHUNK_EMBEDDINGS_DELETE_TRIGGER`).

The fixture uses *literal SQL strings*, not the helper functions. If `_chunk_embeddings_ddl` evolves (say, adding a column or changing the dim parameter), the test fixture won't notice; tests will pass against the stale schema and production will silently differ.

The implementer flagged this as #5. They're right.

**Why it matters:**

- This is exactly the kind of slow-burning bug that causes "works on my machine" symptoms. The test suite proves the *code* is correct against the *fixture schema*; nobody proves the fixture schema matches production.
- R0 Cycle 2 already caught FK PRAGMA drift (the `_enable_sqlite_fks_on_test_engine` listener). The fix there was the right shape — mirror the production listener. The current chunk_embeddings setup didn't go the same route.

**The improvement:**

Import the production DDL helpers into the test fixture:

```python
# tests/conftest.py
def db_engine():
    ...
    from backend.db.database import (
        _chunk_embeddings_ddl,
        _CHUNK_EMBEDDINGS_DELETE_TRIGGER,
    )
    from config.settings import EMBEDDING_CONFIG

    expected_dim = EMBEDDING_CONFIG["openai"]["dimensions"]
    with engine.connect() as conn:
        conn.execute(_text(_chunk_embeddings_ddl(expected_dim)))
        conn.execute(_text(_CHUNK_EMBEDDINGS_DELETE_TRIGGER))
        conn.commit()
```

This way, an evolution of either function instantly propagates to tests. The leading underscore on `_chunk_embeddings_ddl` signals private — that's true for production callers, but the test fixture is an explicit consumer of the production schema definition, so the import is appropriate. (Add a short comment explaining the cross-package import.)

**Resources:**
- The Cycle 2 R0 fix (`_enable_sqlite_fks_on_test_engine`) is the pattern to mirror

---

### Finding #6 — `bibtexparser` parses untitled entries to literal "(untitled)" with no parse-warning surface

**Severity:** Medium
**Category:** Edge cases (BC)
**Reviewer:** BC

**What the code does:**

`paper_service.py:194-198`:

```python
title = entry.get("title", "").strip("{}") or "(untitled)"
```

For a `.bib` entry without a `title` field (legal in BibTeX — `@misc{x, author={…}}` requires no title), we silently coerce to the string literal `"(untitled)"` and write the Paper. Symmetrically, `entry.get("title", "")` defaults to empty-string, which `.strip("{}")` leaves empty, which `or "(untitled)"` rescues.

That's "graceful" but blind. A user pasting a 200-entry Zotero export gets 200 papers in the library, some of which are titled "(untitled)" with no way to tell which entries the user actually meant to ingest. The corresponding `entry.get("ID")` (the bib key) goes into `source_metadata.key`, so the data is recoverable — but the UI surface does not expose it (`LibraryPage` shows `paper.title` only, falling back to no display if title is empty).

**Why it matters:**

- Real-world `.bib` files frequently have malformed entries (missing fields, typos). Silent fallback writes garbage rows.
- The `source_metadata.raw_entry` is preserved (`paper_service.py:206`), so recovery is possible *by hand*, but `(untitled)` rows become hard to triage in a list of 100+.
- Pairs with Finding #2: a multi-entry `.bib` upload also can't surface "5 of 50 entries had no title — here's the key list."

**The improvement:**

Track parse warnings in `create_paper_from_bib` and surface them:

```python
def create_paper_from_bib(db, bib_text, user_id=1) -> tuple[list[Paper], list[str]]:
    parser = bibtexparser.bparser.BibTexParser(common_strings=True)
    db_bib = bibtexparser.loads(bib_text, parser=parser)
    warnings: list[str] = []
    papers: list[Paper] = []
    for entry in db_bib.entries:
        title = entry.get("title", "").strip("{}")
        if not title:
            warnings.append(f"Entry {entry.get('ID', '?')} has no title; skipped")
            continue
        ...
        papers.append(paper)
    db.commit()
    return papers, warnings
```

Then surface `warnings` in the route (Finding #2's response shape handles this naturally). Default policy could be either "skip untitled entries" (above) or "include but tag" (current behavior, but add `warnings` list). Skipping is safer because it doesn't pollute the library.

Also: trap `bibtexparser` parse errors with a try/except wrapping `bibtexparser.loads(...)`. Today a malformed `.bib` (`@article{` with no closing brace) silently returns zero entries, which then routes through the route's `if not papers: 400` — that's an ambiguous error from the client's perspective ("did I pass blank or did parsing fail?").

**Resources:**
- [bibtexparser v1 customizations](https://bibtexparser.readthedocs.io/en/master/tutorial.html#customizations) — including `homogenize_fields` and stricter validation hooks
- [bibtexparser v2 (in beta)](https://bibtexparser.readthedocs.io/en/main/index.html) has explicit error reporting; v1.4 (currently pinned) doesn't

---

### Finding #7 — Hard-coded `user_id=1` proliferates; multi-user migration will be invasive

**Severity:** Medium
**Category:** Architecture (BC)
**Reviewer:** BC, SI

**What the code does:**

`user_id: int = 1` appears as a *function-signature default* in five places:
- `paper_service.py:130` (`create_paper_from_pdf`)
- `paper_service.py:170` (`create_paper_from_bib`)
- `paper_service.py:223` (`create_paper_from_metadata`)
- `paper_service.py:250` (`list_papers`)
- `paper_service.py:303` (`get_paper`)
- `paper_service.py:317` (`delete_paper`)

The HTTP routes don't pass `user_id` at all — they call the service with positional args and let the default kick in. The route docstring (`papers.py:175`) calls this "the (implicit v1) single user".

**Why it matters:**

- Adding auth (v1.5) requires touching all six call sites *and* injecting `user_id` from the request session at the route layer. The function-default pattern *hides* the dependency: a grep for `user_id` finds the defaults but not the implicit pass-through. The next dev will reasonably assume "the service handles auth" because the signature looks ownership-aware — but it's lying.
- The `get_paper` function does `Paper.user_id == user_id` in its `WHERE` clause. Today with `user_id=1` always, that's vacuously true. The auth migration involves *unwiring* this from defaults *and* re-wiring it from a `Depends(get_current_user)` dependency. Easy to miss one call site.
- This is the *opposite* of the multi-user invariant `RAG-DECISIONS.md` argues for — the schema does the work (`user_id NOT NULL DEFAULT 1`), but the service layer dilutes it.

The implementer asked whether `user_id=1` is "intentional and consistently applied" — yes consistently, but with a worse pattern than the obvious alternative.

**The improvement:**

Convert all six functions' signatures to *require* `user_id` (no default), and have one place — the route — supply the constant `1` (with an explanatory comment):

```python
# papers.py
SINGLE_USER_ID = 1   # v1.5: replace with Depends(get_current_user)

@router.get("/", response_model=PaperListResponse)
def list_papers_endpoint(..., db: Session = Depends(get_db)):
    result = paper_service.list_papers(db, user_id=SINGLE_USER_ID, ...)
```

Then v1.5's auth migration:
1. Add `get_current_user: Depends(...)` parameter to each route.
2. Replace `SINGLE_USER_ID` with `current_user.id` at the single call site per route.

Two-line diff per route; the service layer stays untouched. The current default-pattern would touch the service layer too.

This is the same shape as M5's `make_session` factory fixture (`tests/conftest.py:333`) — explicit args, defaults only at the boundary.

**Resources:**
- [FastAPI dependency injection for auth](https://fastapi.tiangolo.com/tutorial/security/) — the canonical pattern this code will adopt

---

### Finding #8 — PDF extraction 400 with no OCR hint

**Severity:** Medium
**Category:** UX / Error semantics (BC, AD) — flagged by implementer (#3)
**Reviewer:** BC, AD

**What the code does:**

`paper_service.py:149-153`:

```python
if not raw_text:
    raise HTTPException(
        status_code=400,
        detail="Could not extract any text from the uploaded PDF.",
    )
```

For a scanned PDF (image-only, no text layer), both `extract_text_pdfminer` and `extract_text_pypdf` return `""`. The user sees an opaque "Could not extract any text" — true but unactionable. The diagnostic "this PDF appears to be scanned/image-only and needs OCR before re-upload" is the thing the user actually needs.

**Why it matters:**

- Real corpora are *full* of scanned PDFs (old conference proceedings, library scans). Users will run into this within the first 10 papers.
- The error code `400` is correct (client problem), but the detail is generic. UI just renders the string as-is in `ErrorBanner`, so the user has no path to recovery.

**The improvement:**

Two changes:

1. **Distinguish scanned vs. corrupt.** A quick heuristic: count pages with `len(reader.pages) > 0` but `len(text) == 0`. If the PDF parses but yields no text, it's almost certainly scanned. If it doesn't parse at all, it's corrupt.

```python
metadata = processor.extract_metadata(file_path)  # already called downstream — move up
if metadata.get("page_count", 0) > 0 and not raw_text:
    raise HTTPException(
        status_code=400,
        detail=(
            f"PDF has {metadata['page_count']} pages but no extractable text — "
            "this is likely a scanned image PDF. Run OCR (e.g. ocrmypdf, "
            "Adobe Acrobat's 'Recognize Text') and re-upload."
        ),
    )
elif metadata.get("page_count", 0) == 0:
    raise HTTPException(
        status_code=400,
        detail="PDF could not be parsed (0 pages detected). The file may be corrupt.",
    )
```

2. **Surface the upload error distinctly in the frontend.** Right now `ErrorBanner` just shows `Upload failed: <message>`. For OCR-detect errors, render a help link or short instructional block, since the recovery action is genuine work (run OCR locally).

**Resources:**
- [ocrmypdf](https://ocrmypdf.readthedocs.io/) — the de facto FOSS OCR pipeline users will reach for
- Future R1.5 could integrate Tesseract directly; flag in `RAG-DECISIONS.md` §production-deltas

---

### Finding #9 — `LibraryPage.tsx` deletes without optimistic update; race against fast clicks

**Severity:** Medium
**Category:** Frontend UX (FE)
**Reviewer:** FE

**What the code does:**

`LibraryPage.tsx:217-227`:

```tsx
const deleteMutation = useMutation({
  mutationFn: (id: number) => papersApi.delete(id),
  onSuccess: () => {
    queryClient.invalidateQueries({ queryKey: ['papers'] });
    ...
  },
  ...
});
```

Click "Delete" → `window.confirm` → if accepted, `deleteMutation.mutate(id)`. The mutation fires async; the paper stays visible until `onSuccess` fires and the list re-fetches.

Two issues:

1. **No `isPending` UI on the delete button.** The user sees the row stays visible for 200-800ms (the round trip). A second click does *nothing* (mutation is in-flight) but feedback is unclear. The user might think the delete didn't register.
2. **Optimistic update is the cure but isn't done.** TanStack Query's pattern is `onMutate: optimistic remove → setQueryData; onError: rollback`. The list page is exactly the place this pattern shines.

Compare to the existing app's HomePage (sessions delete) — let me check that to see whether the project's convention is consistently lazy or optimistic. (Implementer should compare; if HomePage is also lazy, the deferral is consistent. If it's optimistic, R1 regressed the pattern.)

**Why it matters:**

- For users with slow connections (RAG users tend to be on home networks, not corporate fiber), the 200-800ms latency is noticeable.
- The same bug, in M7, was the kind of polish item that drove FINAL-CRITIQUE.md — worth catching early.

**The improvement:**

Either:
- **Minimal:** Add `disabled={deleteMutation.isPending}` to the Delete button and a short "Deleting…" label. Cheap; partial fix.
- **Full:** Implement optimistic update:

```tsx
const deleteMutation = useMutation({
  mutationFn: (id: number) => papersApi.delete(id),
  onMutate: async (id) => {
    await queryClient.cancelQueries({ queryKey: ['papers'] });
    const prev = queryClient.getQueryData<PaperListResponse>(['papers', debouncedSearch, source, page]);
    if (prev) {
      queryClient.setQueryData(['papers', debouncedSearch, source, page], {
        ...prev,
        items: prev.items.filter(p => p.id !== id),
        total: prev.total - 1,
      });
    }
    return { prev };
  },
  onError: (_err, _id, ctx) => {
    if (ctx?.prev) queryClient.setQueryData(['papers', debouncedSearch, source, page], ctx.prev);
    setError('Delete failed');
  },
  onSettled: () => queryClient.invalidateQueries({ queryKey: ['papers'] }),
});
```

(Note: the `queryKey` includes the filter params, which makes optimistic update slightly more verbose than usual. Worth it for the snappiness.)

**Resources:**
- [TanStack Query — Optimistic Updates](https://tanstack.com/query/latest/docs/framework/react/guides/optimistic-updates)

---

### Finding #10 — Frontend test coverage gaps: source filter, delete confirmation, pagination, no-results

**Severity:** Medium
**Category:** Test quality (FE)
**Reviewer:** FE

**What the code does:**

`frontend/src/pages/__tests__/LibraryPage.test.tsx` has 5 tests:

1. Renders empty state.
2. Renders papers from mocked list.
3. Debounces search (after 300ms, list called once).
4. Triggers `papersApi.upload` on file pick.
5. Renders upload error in ErrorBanner.

That's good coverage of the *new* mechanics (debounce, upload happy/error). But the page has more behavior:

- **Source filter** — the `<select>` triggers a re-query. Untested.
- **Delete with confirm** — `window.confirm` returns true → `papersApi.delete` called. Untested. (Behavior depends on mocking `window.confirm`, which Vitest can do via `vi.spyOn(window, 'confirm').mockReturnValue(true)`.)
- **Pagination prev/next buttons** — disabled at boundaries; click increments page; query re-runs with new page. Untested.
- **"No papers match your filters"** — the *filtered* empty state (separate from the unfiltered "No papers yet" empty state). Untested. Visible logic: `{debouncedSearch || source ? 'No papers match your filters.' : 'No papers yet. ...'}`. Two branches, one tested.
- **BibTeX paste flow** — `uploadBib` mutation + textarea clearing on success. Untested.
- **Filter reset to page 1** — the `handleSearchChange` and `handleSourceChange` both `setPage(1)`. The implementer's comment specifically calls out the bug this guards against ("user lands on page 3 of a now-smaller filtered set"). Untested.

**Why it matters:**

- The implementer wrote a guard comment for filter-reset-to-page-1. That comment is documentation of intent; tests are enforcement. Without a test, a future refactor (e.g. consolidating filter state into a reducer) could easily drop the reset and the bug regression is silent.
- `window.confirm` is the most fragile UX seam — the user can cancel. The test "does the cancel branch *not* fire the delete API?" is a basic correctness test.

**The improvement:**

Add 5 tests (one per gap above). Sketch for the highest-value two:

```tsx
it('resets page to 1 when source filter changes', async () => {
  vi.mocked(papersApi.list).mockResolvedValue(mockAxiosResponse({
    items: samplePapers, total: 50, page: 1, page_size: 20,
  }));
  const { user, queryClient } = renderWithProvidersAndUser(<LibraryPage />);
  lastQueryClient = queryClient;
  // navigate to page 2
  await user.click(await screen.findByRole('button', { name: /next/i }));
  // change source filter; should reset to page=1
  await user.selectOptions(screen.getByLabelText(/filter by source/i), 'bib');
  // verify the most recent list() call carried page=1
  await waitFor(() => {
    const lastCall = vi.mocked(papersApi.list).mock.calls.at(-1)![0];
    expect(lastCall).toMatchObject({ page: 1, source: 'bib' });
  });
});

it('cancelling the delete confirm does NOT call papersApi.delete', async () => {
  vi.mocked(papersApi.list).mockResolvedValue(mockAxiosResponse({
    items: samplePapers, total: 2, page: 1, page_size: 20,
  }));
  vi.spyOn(window, 'confirm').mockReturnValue(false);
  const { user, queryClient } = renderWithProvidersAndUser(<LibraryPage />);
  lastQueryClient = queryClient;
  const deleteBtns = await screen.findAllByRole('button', { name: /delete/i });
  await user.click(deleteBtns[0]);
  expect(papersApi.delete).not.toHaveBeenCalled();
});
```

**Resources:**
- [Testing Library — querying within elements](https://testing-library.com/docs/dom-testing-library/api-within/) for the per-card delete button case
- [Vitest spies on globals](https://vitest.dev/api/vi.html#vi-spyon) — for `window.confirm`

---

### Finding #11 — LibraryPage accessibility: drag-and-drop ARIA, async upload completion ARIA-live

**Severity:** Medium-low
**Category:** Frontend a11y (FE)
**Reviewer:** FE

**What the code does:**

`LibraryPage.tsx:283-301` (the Add section):

```tsx
<label htmlFor="paper-upload" ...>Upload PDF or .bib file</label>
<input id="paper-upload" type="file" ... aria-label="Upload PDF or bib file" ... />
```

Good — the label *and* `aria-label` are both present (slight redundancy is fine for screen readers).

Issues:

1. **No drag-and-drop affordance.** The component documents itself as offering "file picker for PDFs and .bib uploads" — no drop zone. That's a UX gap, not just a11y. A user dragging a PDF onto the page sees nothing happen; the file opens in a new browser tab. Some users will discover this is the dominant interaction pattern in similar tools (DOI, ArXiv UIs).
2. **No `aria-live` region for upload completion.** Screen reader users dropping a file don't get audible feedback when the upload succeeds. The list updates (because `invalidateQueries`), but a screen reader announces nothing because the new row's insertion isn't announced by default.
3. **`SourceBadge` uses inline `style` for the colored chip but no `aria-label`.** A screen reader reads the literal source name ("upload" / "bib" / "manual"), which is fine but could be clearer ("source: uploaded PDF").
4. **`window.confirm` is accessible by default** (browser dialog), so no fix needed there.

**Why it matters:**

- LibraryPage is the first new full-page surface since M3. Setting the a11y bar here matters for the rest of R-series.
- The drag-and-drop gap is a UX issue beyond a11y.

**The improvement:**

For the Cycle 1 batch, the cheapest fix is to add an `aria-live="polite"` status region:

```tsx
<div role="status" aria-live="polite" aria-atomic="true" style={{ position: 'absolute', left: '-9999px' }}>
  {uploadMutation.isSuccess && `Uploaded ${lastUploadedName}`}
  {uploadMutation.isPending && `Uploading...`}
</div>
```

Drag-and-drop is a bigger feature; defer to the next R-iteration but file a follow-up.

**Resources:**
- [W3C ARIA Live Regions](https://www.w3.org/WAI/ARIA/apg/practices/live-regions/) — `role="status"` pattern for async confirmations
- [React DnD or browser-native DnD events](https://developer.mozilla.org/en-US/docs/Web/API/HTML_Drag_and_Drop_API) for the follow-up

---

### Finding #12 — `POST /papers/` JSON branch returns 200 instead of 201 (REST convention)

**Severity:** Low
**Category:** API design (AD)
**Reviewer:** AD

**What the code does:**

`backend/api/v1/papers.py:107`:

```python
@router.post("/", response_model=PaperResponse)
async def create_paper(...):
```

The route returns 200 on success by default (FastAPI's POST default). Conventionally, *creating* a resource returns `201 Created` with a `Location` header pointing to the new resource (`/papers/{id}`).

**Why it matters:**

- Tooling that uses `2xx`-loose checks works fine; tooling that distinguishes `200` vs `201` (some HTTP test frameworks, API contract validators) will flag this.
- Internal consistency: the project's existing `POST /sessions/` also returns 200 today (so this is project-consistent, not regressed). But the M3-CRITIQUE flagged that as "low-priority"; R1 had the chance to break the pattern.
- `DELETE /papers/{id}` correctly returns 204, which is the right move. The asymmetry between DELETE and POST is a smell.

**The improvement:**

Add `status_code=201` to the POST route, and optionally a `Location` header:

```python
@router.post("/", response_model=PaperResponse, status_code=201)
async def create_paper(...):
    ...
    paper = paper_service.create_paper_from_metadata(db, meta.model_dump())
    response = _paper_to_response(db, paper)
    # FastAPI's response_model wraps, but we can also stuff a Location header in the
    # surrounding `Response`:
    return response
```

For the `Location` header, switch to `JSONResponse` and set it explicitly. Optional polish.

(Note: the response status changes affect `test_upload_pdf_creates_paper_chunks_and_embeddings` and others that assert `resp.status_code == 200`. The test update is mechanical.)

**Resources:**
- [RFC 7231 §6.3.2 — 201 Created](https://datatracker.ietf.org/doc/html/rfc7231#section-6.3.2)
- [FastAPI status code customization](https://fastapi.tiangolo.com/tutorial/response-status-code/)

---

### Finding #13 — `GET /papers/{id}/chunks` exists but isn't reused in `GET /papers/{id}` body

**Severity:** Low
**Category:** API design (AD)
**Reviewer:** AD

**What the code does:**

`GET /papers/{id}` returns the full paper *with* `chunks` embedded (via `PaperWithChunksResponse.chunks`). `GET /papers/{id}/chunks` returns just the chunks.

The sub-resource endpoint duplicates query logic:

```python
# GET /{paper_id}
return resp["chunks"] = [ChunkResponse.model_validate(c) for c in paper.chunks]

# GET /{paper_id}/chunks
chunks = db.query(Chunk).filter(Chunk.paper_id == paper_id).order_by(Chunk.chunk_index.asc()).all()
return [ChunkResponse.model_validate(c) for c in chunks]
```

The detail-route uses `paper.chunks` (relationship, default order); the sub-resource explicitly orders by `chunk_index`. Are these ordering semantics actually the same? The `Chunk.chunk_index` is set sequentially at ingest (`enumerate(chunk_texts)`), so they should produce the same order — but the relationship-default order isn't pinned via `order_by=Chunk.chunk_index.asc()` on the `relationship(...)` definition. A future schema change (adding pagination, soft-delete, etc.) could diverge.

**Why it matters:**

- Subtle drift. The detail-page and chunks-only endpoint should return chunks in the same order; today that's an accident of insertion order.
- The duplicated SQL is a maintenance smell.

**The improvement:**

Either:
1. **Pin the order on the relationship:**

```python
chunks: Mapped[list["Chunk"]] = relationship(
    back_populates="paper",
    cascade="all, delete-orphan",
    order_by="Chunk.chunk_index",
)
```

Then the chunks-only endpoint can use the relationship too: `chunks = paper_service.get_paper(db, paper_id).chunks`.

2. **Or:** Pull the chunks-only logic into the service layer as `list_chunks(db, paper_id, user_id)` and have both routes call it. Then the detail route fetches the paper, the chunks route fetches both — and the SQL is in one place.

Option 1 is the minimal fix.

**Resources:**
- [SQLAlchemy `relationship(order_by=...)`](https://docs.sqlalchemy.org/en/20/orm/relationship_api.html#sqlalchemy.orm.relationship.params.order_by)

---

### Finding #14 — `_save_upload_file` uses `shutil.copyfileobj` without size limit; potential DoS

**Severity:** Low (single-user-v1) → High (multi-user-v1.5)
**Category:** Security / Robustness (BC)
**Reviewer:** BC

**What the code does:**

`paper_service.py:72-79`:

```python
def _save_upload_file(file: UploadFile) -> Path:
    ...
    dest = _PAPERS_DIR / f"{stem}-{uuid.uuid4().hex[:8]}{suffix}"
    with dest.open("wb") as out:
        shutil.copyfileobj(file.file, out)
    return dest
```

No bound on the file size. A malicious or accidental 10 GB upload fills disk.

**Why it matters:**

- Single-user v1, low. The user uploads their own PDFs; if they upload 10 GB, that's on them.
- Multi-user v1.5: critical. Anonymous upload is a trivial DoS vector.
- The local `_PAPERS_DIR` is on the same disk as the SQLite DB. Disk-full → DB writes fail → app dies.

**The improvement:**

Two layers:

1. **Application limit at FastAPI level:** Add a `max_size` parameter:

```python
async def _handle_file_upload(db: Session, file: Any) -> dict[str, Any]:
    MAX_SIZE_BYTES = 100 * 1024 * 1024  # 100 MiB — most papers are <20 MiB
    # ... (sniff filename) ...
    # Read in chunks, abort if size exceeded:
    bytes_so_far = 0
    chunk_size = 1024 * 1024
    while chunk := await file.read(chunk_size):
        bytes_so_far += len(chunk)
        if bytes_so_far > MAX_SIZE_BYTES:
            raise HTTPException(status_code=413, detail=f"File too large (>{MAX_SIZE_BYTES} bytes)")
        out.write(chunk)
```

2. **Web-server limit:** uvicorn/gunicorn `--limit-request-body` flag, set at the deploy boundary. Defense in depth.

For v1, document the deferral in `RAG-DECISIONS.md` §production-deltas.

**Resources:**
- [FastAPI file upload — handling large files](https://fastapi.tiangolo.com/tutorial/request-files/#what-is-form-data) — note FastAPI loads files into memory by default unless you use `SpooledTemporaryFile` semantics
- [HTTP 413 Payload Too Large](https://developer.mozilla.org/en-US/docs/Web/HTTP/Status/413)

---

### Finding #15 — `_paper_to_response` returns dict, not Pydantic; bypasses `response_model` validation

**Severity:** Low
**Category:** Type safety / FastAPI ergonomics (AD)
**Reviewer:** AD

**What the code does:**

`_paper_to_response` returns a `dict[str, Any]` keyed by string. FastAPI's `response_model=PaperResponse` validates that the dict *can* coerce to `PaperResponse`, so this works. But:

- Type-checkers can't catch field name typos in the dict literal (`"chunks_count"` vs `"chunk_count"`).
- The intermediate `_EmbeddingStatusSummary` *is* a Pydantic model, but it's stuffed into the dict as a nested object — FastAPI flattens it on serialization, which is fine but obfuscates the data flow.
- The route handler's return signature is `dict[str, Any]`, which propagates up: `list_papers_endpoint` returns `dict[str, Any]` indirectly. Future readers can't quickly see what shape they're returning.

**Why it matters:**

- Vitest doesn't catch this; mypy might (depending on strictness); the FastAPI response validation does catch obvious mismatches at runtime, in tests. So it's caught somewhere, but the layered indirection is more fragile than necessary.

**The improvement:**

Return a Pydantic `PaperResponse` instance directly:

```python
def _paper_to_response(db: Session, paper: Paper) -> PaperResponse:
    chunks = list(paper.chunks or [])
    summary = _EmbeddingStatusSummary(
        ready=sum(1 for c in chunks if c.embedding_status == "ready"),
        failed=sum(1 for c in chunks if c.embedding_status == "failed"),
        pending=sum(1 for c in chunks if c.embedding_status == "pending"),
    )
    return PaperResponse(
        id=paper.id, ...,
        chunks_count=len(chunks),
        embedding_status_summary=summary,
    )
```

Now mypy can catch typos, and the data flow is explicit.

(Note: for `PaperWithChunksResponse` (the detail route), use `PaperWithChunksResponse(**resp.model_dump(), chunks=[...])` or compose with `model_copy(update={"chunks": ...})`.)

**Resources:**
- [Pydantic v2 model construction patterns](https://docs.pydantic.dev/latest/usage/models/#helper-functions)

---

### Finding #16 — `chunk_embeddings` virtual-table-trigger asymmetry: insert path is manual, delete is automatic

**Severity:** Low (informational)
**Category:** Schema invariants (SI)
**Reviewer:** SI

**What the code does:**

- Delete: `trg_chunks_delete_embeddings` trigger cleans up `chunk_embeddings` rows when their parent `chunks` row is deleted. (Required because vec0 virtual tables don't participate in FK CASCADE.)
- Insert: manual `INSERT INTO chunk_embeddings(...)` in `paper_service.py:107-115`. No trigger; no constraint says "every `chunks` row must have a matching `chunk_embeddings` row".

So:
- Chunks with `embedding_status='ready'` *should* have a `chunk_embeddings` row.
- Chunks with `embedding_status='pending'` or `'failed'` *should NOT*.

This invariant is enforced only by the application code path, not the schema. A bug that writes `status='ready'` without inserting the embedding silently produces a chunk that retrieval can't find — but the UI shows "ready" and you don't notice.

**Why it matters:**

- For R1 alone: low. The single write path (`_embed_and_store_chunks`) keeps the invariant by construction.
- For R2 onward: the retrieval layer's KNN query joins `chunk_embeddings` → `chunks`. Any drift produces false-empty results.

**The improvement:**

Add a periodic *consistency check* (not a runtime trigger — INSERT triggers on virtual tables aren't supported). Either:

1. A pytest/CI invariant check:

```python
def test_invariant_ready_chunks_have_embedding_rows(db_session):
    cur = db_session.execute(text(
        "SELECT c.id FROM chunks c "
        "LEFT JOIN chunk_embeddings ce ON c.id = ce.chunk_id "
        "WHERE c.embedding_status = 'ready' AND ce.chunk_id IS NULL"
    )).fetchall()
    assert cur == []
```

2. A `health_check` endpoint that surfaces drift counts (operational diagnostic).

For Cycle 1: just document the invariant in `Chunk.embedding_status`'s docstring. Real fix is post-R2 when retrieval surfaces it.

**Resources:**
- [sqlite-vec — virtual table semantics](https://github.com/asg017/sqlite-vec) — confirms no insert triggers on virtual tables

---

## Cross-reviewer debate notes

- **#1 (source enum drift)** and **#2 (.bib response shape)** both touch the JSON-body branch — but #1 is a real data-integrity concern, #2 is a contract bug. They're orthogonal; both rank above the rest.
- **#3 (embedding_status atomicity)** ranks higher than the implementer's "deferred" #1 (N+1) because it has a non-zero corruption window. The N+1 is bounded by `page_size=20`; the atomicity issue, while rare, is unbounded in damage.
- **#4 (N+1)** stays Medium not High because (a) implementer documented the deferral, (b) `page_size` caps the row scan, (c) the fix is straightforward when needed.
- **#5 (test fixture drift)** is the kind of finding R0 already taught a lesson on — same pattern, repeated. Worth fixing now to make the lesson stick.
- **#11 (a11y)** ranks Medium-low because the upload UX is already typable + labelled; ARIA-live is the polish layer.
- **#12, #13, #15** are all in the "API hygiene" cluster — single batch fix when convenient. Low severity individually.
- **#16** is informational only — no action this cycle.

---

## Summary table

| # | Finding | Severity | Category | Source | Reviewer(s) |
|---|---------|----------|----------|--------|-------------|
| 1 | Source enum drift (RAG-DECISIONS vs code vs UI) | High | Schema integrity | Impl-flagged #4 | SI, BC, AD |
| 2 | `.bib` multi-entry POST returns only first paper | High | API design / UX | Impl-flagged #2 | AD, BC |
| 3 | `embedding_status` lifecycle / atomicity gap | Medium-high | Robustness | New | SI, BC |
| 4 | N+1 in `_paper_to_response` | Medium | Performance | Impl-flagged #1 | BC, AD |
| 5 | Test fixture drift vs `init_db()` | Medium | Test infra | Impl-flagged #5 | SI |
| 6 | `.bib` untitled-entry silent fallback | Medium | Edge cases | New | BC |
| 7 | Hard-coded `user_id=1` defaults proliferate | Medium | Architecture | New | BC, SI |
| 8 | PDF 400 with no OCR hint | Medium | UX | Impl-flagged #3 | BC, AD |
| 9 | Delete without optimistic update / isPending | Medium | Frontend UX | New | FE |
| 10 | Frontend test gaps (filter, delete, pagination) | Medium | Test quality | New | FE |
| 11 | LibraryPage a11y (ARIA-live, DnD) | Medium-low | a11y | New | FE |
| 12 | POST returns 200, not 201 | Low | REST conv | New | AD |
| 13 | Detail vs chunks-only ordering not pinned | Low | API design | New | AD |
| 14 | `_save_upload_file` has no size limit | Low (v1) | Security | New | BC |
| 15 | `_paper_to_response` returns dict, not model | Low | Type safety | New | AD |
| 16 | `chunk_embeddings` insert path has no schema-level invariant | Low (info) | Schema invariants | New | SI |

**Cycle-1 priority for `/critique-fix`:** address #1, #2, #3, #5, #6, #10 (the "real bugs" tier). #4, #7, #8, #9, #11 are next-tier polish — pick what's quick. #12-16 can be a single cleanup batch.

