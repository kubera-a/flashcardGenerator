# Critique: R1 — Paper ingestion + Library page (Cycle 2)

**Diff:** `feature/rag-r0-pre-work..HEAD` (post Cycle-1 fixes `ad7f0a8`)
**Cycle-1 fixes applied:** #1 source enum drift, #2 `.bib` multi-entry response, #3 `_embed_and_store_chunks` atomicity, #5 fixture drift, #6 `.bib` untitled handling, #10 frontend test gaps
**Reviewer set:** 4 lenses synthesized — Backend correctness (BC), API design (AD), Frontend (FE), Schema + invariants (SI).
**Posture:** Hunt for (a) issues Cycle 1 introduced or missed and (b) regressions the test suite doesn't catch (especially type-error class — vitest-blind, mypy not in CI).

## Findings (ranked by severity)

---

### Finding #C2-1 — `_embed_and_store_chunks` rollback path: `db.refresh(c)` on detached objects can ResourceClosedError

**Severity:** Medium-high
**Category:** Robustness (BC) — INTRODUCED by Cycle 1 fix to #3
**Reviewer:** BC, SI

**What the code does:**

`backend/services/paper_service.py:135-140`:

```python
except Exception as exc:
    logger.exception(...)
    db.rollback()
    for cid in chunk_ids:
        persisted = db.get(Chunk, cid)
        if persisted is not None:
            persisted.embedding_status = "failed"
    db.commit()
    return
```

The intent is right: rollback discards partial vec0 inserts, then re-fetch fresh chunk rows from the DB and mark them failed.

But there are two real issues:

1. **`db.get(Chunk, cid)` from a SQLite `StaticPool` session after a rollback that included an SQL error from a virtual table can hit a closed cursor on SQLAlchemy 2.x.** The vec0 virtual table is not transactional in the strict SQLAlchemy sense — when `INSERT INTO chunk_embeddings` raises (e.g. dimension mismatch, IntegrityError on the `chunk_id` primary key), the connection may end up in an invalid state where the next `db.get(...)` requires the rollback to actually fire on the underlying DBAPI connection. The test path that mocks `embed_client.embed.side_effect = RuntimeError(...)` never triggers this — the failure happens BEFORE any INSERT, so the rollback is trivial. The dangerous path (mid-loop INSERT raising) **has no test**. So the new code "passes tests" without exercising its real value-add.

2. **Symmetry regression:** before Cycle 1, the loop was `for c in chunks: c.embedding_status = "failed"; db.commit()` — no rollback, no `db.get`. The ORM dirty-tracker handles the status flip. The new code adds a `db.rollback()` even on the `embed_client.embed(...)` failure path (where no INSERT has fired yet), which:
   - Cancels nothing useful (no INSERTs were executed yet).
   - Expires the `chunks` objects, forcing the re-fetch loop.
   - Means **every embed failure now does 1 round trip per chunk** for the `db.get(...)` lookups (we already had the IDs, so this is wasteful).

The test `test_embed_failure_marks_chunks_failed_not_ready` still passes — but only by accident: `tmp_paper` returns chunks with IDs already populated and the session's identity map still has them.

**Why it matters:**

- The "mid-loop INSERT raising" case — the one Cycle 1 #3 was actually about — is not covered by a test. If the rollback-then-refetch path has a subtle bug (e.g. `db.get(Chunk, cid)` returning `None` because the session is in an inconsistent state, or raising `InvalidRequestError`), production would crash where v1 should just mark chunks `'failed'`. Cycle 1 traded one corruption window (vec0 INSERT mid-loop with no recovery) for a possibly-different one (rollback-then-refetch with no test).
- The performance hit on the no-INSERT failure path is small (~N extra queries on the failure path) but the test for it (the existing `test_embed_failure_marks_chunks_failed_not_ready`) has 2 chunks — too small to notice.

**The improvement:**

Two changes:

1. **Add a real test for the mid-loop INSERT failure path.** Mock `db.execute` to raise on the *second* call (so chunk 1's INSERT succeeds, chunk 2's raises). Assert post-state:
   - `db_session.execute("SELECT count(*) FROM chunk_embeddings WHERE chunk_id IN (...)").scalar() == 0` (rollback discarded chunk 1's INSERT)
   - All chunks have `embedding_status='failed'`
   - No exception propagates

   This is the test Cycle 1 should have written. Without it, the fix is unproven.

2. **Branch the recovery path** so the embed-call failure (no INSERTs yet) doesn't pay for an unnecessary rollback:

```python
try:
    embed_client = EmbeddingInterface(provider="openai")
    vectors = embed_client.embed(texts_to_embed)
except Exception as exc:
    # Embed failed before any INSERT — no rollback needed.
    logger.exception("Embedding failed for %d chunks; marking 'failed'. err=%s", len(chunks), exc)
    for c in chunks:
        c.embedding_status = "failed"
    db.commit()
    return

try:
    for chunk, vec in zip(chunks, vectors, strict=True):
        db.execute(text("INSERT INTO chunk_embeddings(chunk_id, embedding) VALUES (:cid, :e)"),
                   {"cid": chunk.id, "e": _serialize_vector(vec)})
        chunk.embedding_status = "ready"
    db.commit()
except Exception as exc:
    # Storage failed mid-loop — rollback partial inserts, re-fetch, mark failed.
    logger.exception("Storage failed for %d chunks; rolling back + marking 'failed'. err=%s", len(chunks), exc)
    db.rollback()
    for cid in chunk_ids:
        persisted = db.get(Chunk, cid)
        if persisted is not None:
            persisted.embedding_status = "failed"
    db.commit()
```

Cleaner: each failure mode has its right-sized recovery. Tests can target each path separately.

---

### Finding #C2-2 — `Literal["upload","bib","manual"]` rejects v1.5 'zotero' without an explicit schema bump

**Severity:** Medium
**Category:** Schema integrity (SI) — INTRODUCED by Cycle 1 fix to #1
**Reviewer:** SI, AD

**What the code does:**

`backend/db/schemas.py:13`:

```python
PaperSource = Literal["upload", "bib", "manual"]
```

And `PaperCreate.source: PaperSource = "manual"`.

This pin is correct for R1's shipped data — but it's now actively hostile to the planned v1.5 Zotero migration. When v1.5 adds Zotero ingest, every code path that *creates* a Paper via the JSON branch will need to add `'zotero'` to this Literal AND to:
- The frontend filter dropdown in `LibraryPage.tsx`
- The `SourceBadge` color map
- Any `Paper.source` documentation comments

That's coordinated multi-site editing — exactly what Cycle 1's #1 was trying to prevent. The "fix" replaced one drift hazard with a different drift hazard: instead of writers and docs drifting silently, future writers will get hard validation errors (better) — but the dispersed edit sites mean the schema bump touches the same number of locations.

**The drift hazard isn't gone; it's been transmuted from "silent" to "loud".** Loud is better, but neither is great.

**Why it matters:**

- v1.5's Zotero PR will need to touch at least 4 files in coordinated fashion. The implementer of that PR will discover this on the first failing test.
- The `RAG-DECISIONS.md` comment now says `'zotero' (R1 reserved); valid in v1.5` — but the type literal doesn't ALLOW `'zotero'` yet. A reviewer reading the spec believes Zotero "works"; the code rejects it. Documentation/code drift, in a different shape.

**The improvement:**

Two competing approaches:

**Approach A — Single source of truth:**

Move the literal definition to a single module (e.g. `config/sources.py` or `backend/db/source_types.py`):

```python
# backend/db/source_types.py
from typing import Literal

# v1: shipped writers
PaperSourceLiteral = Literal["upload", "bib", "manual"]
# v1.5: + "zotero"
ALL_PAPER_SOURCES = ("upload", "bib", "manual")  # used by validation
FRONTEND_SOURCE_LABELS = {  # exported via OpenAPI for the frontend to discover
    "upload": "Upload",
    "bib": "BibTeX",
    "manual": "Manual",
}
```

Then expose `ALL_PAPER_SOURCES` via a `GET /papers/sources` endpoint and have the frontend dropdown render from that. Now v1.5's Zotero migration is a 1-file edit (the source_types module) + the new endpoint serves the new label.

**Approach B — Accept the dispersed edits, document them:**

Add a `# v1.5-Zotero-touch-points` grep marker to each of the 4 files:

```python
# v1.5-Zotero-touch-points: add "zotero" to this Literal when Zotero ingest ships.
PaperSource = Literal["upload", "bib", "manual"]
```

A grep `# v1.5-Zotero-touch-points` then enumerates all the sites. Less clean but a zero-refactor band-aid.

For now, Approach B is the cheap correct move; Approach A is the post-v1.5 refactor.

---

### Finding #C2-3 — Frontend `papersApi.upload` (file picker) doesn't surface `parse_warnings` when user picks a `.bib`

**Severity:** Medium
**Category:** UX / Frontend (FE) — INTRODUCED by Cycle 1 fix to #2
**Reviewer:** FE, AD

**What the code does:**

`frontend/src/api/client.ts:153-161`:

```typescript
upload: async (file: File) => {
  const fd = new FormData();
  fd.append('file', file);
  return api.post('/papers/', fd, {
    headers: { 'Content-Type': 'multipart/form-data' },
  });
},
```

A user picking a `.bib` from the file picker routes through `papersApi.upload(file)`, not `papersApi.uploadBib(text)`. The backend still routes by filename suffix to the `.bib` parser, so the response shape is `PaperBibUploadResponse` (multi-paper + warnings).

`frontend/src/pages/LibraryPage.tsx:216-228` — the `uploadMutation`:

```tsx
const uploadMutation = useMutation({
  mutationFn: (file: File) => papersApi.upload(file),
  onSuccess: () => {
    queryClient.invalidateQueries({ queryKey: ['papers'] });
    setError(null);
    if (fileInputRef.current) { fileInputRef.current.value = ''; }
  },
  ...
});
```

The `onSuccess` discards the response (`onSuccess: () => ...`, not `onSuccess: (resp) => ...`). So when a user picks a 50-entry `.bib` from the file picker, warnings are silently dropped, and the user can't tell which entries were skipped.

Cycle 1 fixed this only on the `uploadBibMutation` path (the textarea), not the `uploadMutation` path (the file picker).

**Why it matters:**

- This is exactly the Cycle 1 fix's blind spot. Cycle 1 #2 fix added warnings handling, but only on one of the two `.bib` ingress paths.
- A user uploading a `.bib` *as a file* gets no parse-warning feedback. A user pasting BibTeX into the textarea does. Both are first-class paths in the UI.

**The improvement:**

Hoist the warnings-handling logic into a shared helper and use it for both mutations:

```tsx
function handleUploadSuccess(resp: { data: unknown }, setError: (s: string | null) => void) {
  const data = resp.data as {
    items?: unknown[];
    total?: number;
    parse_warnings?: string[];
  };
  // PDF single-shape: no `items`/`total`/`parse_warnings`. Treat as success-no-warnings.
  const warnings = data.parse_warnings ?? [];
  if (warnings.length > 0) {
    setError(
      `Imported ${data.total ?? 0} paper${data.total === 1 ? '' : 's'}; ` +
        `${warnings.length} entr${warnings.length === 1 ? 'y' : 'ies'} skipped: ` +
        warnings.join('; '),
    );
  } else {
    setError(null);
  }
}

const uploadMutation = useMutation({
  mutationFn: (file: File) => papersApi.upload(file),
  onSuccess: (resp) => {
    queryClient.invalidateQueries({ queryKey: ['papers'] });
    if (fileInputRef.current) fileInputRef.current.value = '';
    handleUploadSuccess(resp, setError);
  },
  ...
});

const uploadBibMutation = useMutation({
  mutationFn: (text: string) => papersApi.uploadBib(text),
  onSuccess: (resp) => {
    queryClient.invalidateQueries({ queryKey: ['papers'] });
    setBibText('');
    handleUploadSuccess(resp, setError);
  },
  ...
});
```

Add a frontend test for the file-picker-with-.bib path.

---

### Finding #C2-4 — `bibtexparser.bparser.BibTexParser` constructor side-effect leak

**Severity:** Low
**Category:** Cleanup (BC) — pre-existing, missed by Cycle 1 #6 fix
**Reviewer:** BC

**What the code does:**

`backend/services/paper_service.py:259-265`:

```python
try:
    parser = bibtexparser.bparser.BibTexParser(common_strings=True)
    parser.ignore_nonstandard_types = False
    db_bib = bibtexparser.loads(bib_text, parser=parser)
except Exception as exc:
    warnings.append(f"BibTeX parse failed: {exc}")
    return [], warnings
```

`bibtexparser` v1.x stores parser-level state on a module-global cache in some configurations. The `common_strings=True` option mutates a class-level dict on first construction. Re-running this code with `common_strings=False` later in the same process can produce inconsistent results.

Also: `parser.ignore_nonstandard_types = False` is the default — setting it explicitly is a no-op. The comment that used to justify it ("Don't raise on duplicates — Zotero exports often contain them") is gone (lost in Cycle 1's refactor of the function), and the line itself is now meaningless.

**Why it matters:**

- The `parser.ignore_nonstandard_types = False` line is dead code that suggests a behaviour it doesn't enforce. Future readers will think it's load-bearing.
- The `common_strings=True` global mutation is benign for v1 (one config) but worth a comment so v1.5 doesn't get bitten.

**The improvement:**

```python
try:
    # `common_strings=True` mutates a class-level dict on first
    # construction — safe in v1 because we only ever use one parser
    # configuration. The `ignore_nonstandard_types=False` was the
    # implicit default; left out for clarity.
    parser = bibtexparser.bparser.BibTexParser(common_strings=True)
    db_bib = bibtexparser.loads(bib_text, parser=parser)
except Exception as exc:
    warnings.append(f"BibTeX parse failed: {exc}")
    return [], warnings
```

---

### Finding #C2-5 — `clean_text` destroys paragraph breaks; `segment_content` produces 1 chunk per paper

**Severity:** High (latent — surfaces in R2)
**Category:** Algorithm / Domain (BC) — pre-existing in `modules/pdf_processor.py`, exposed by R1's first real use of `segment_content` in a chunking context
**Reviewer:** BC

**What the code does:**

`modules/pdf_processor.py:137`:

```python
cleaned_text = " ".join(cleaned_text.split())
```

This collapses ALL whitespace — including the `\n\n` paragraph separators — to single spaces. Then `segment_content` (line 163) splits on `\n\n`:

```python
paragraphs = text.split("\n\n")
```

After `clean_text`, there are no `\n\n` in the text. So `paragraphs` is a list of length 1: the entire paper. `segment_content` returns one chunk per paper (capped at CHUNK_SIZE=12000 chars).

For R1: this is invisible. We chunk, embed, store — one chunk per paper, all `'ready'`. Tests pass.

For R2 (retrieval): catastrophic. KNN-search over one-chunk-per-paper means **the citation system returns whole-paper "chunks"** with no fine-grained provenance. The latency budget in `RAG-DECISIONS.md` §1 assumes "retrieval k: 3 chunks for Explain" — if k=3 papers are returned as 3 whole-papers, the LLM context blows up to N×12000 chars per Explain, breaking both the latency and the cost budget.

`tests/api/test_papers.py:_patch_pdf_extraction` actually demonstrates this — the canned text has `\n\n` paragraph breaks, but after `clean_text` it's one line. Yet the test asserts `chunks_count >= 1`, hiding the real "always 1" behavior.

**Why it matters:**

- This is the single highest-severity issue in R1, but it lives in M-series `pdf_processor.py`. R1 is the first caller that depends on the paragraph-chunking *property*; M1-M3's PDF processing used the same code path for whole-document LLM generation, where one chunk was acceptable.
- The fix is a one-line refactor of `clean_text` to preserve `\n\n` between paragraphs while still removing single-line whitespace artifacts.

**The improvement:**

Replace the whitespace collapse with a paragraph-preserving version:

```python
# modules/pdf_processor.py
def clean_text(self, text: str) -> str:
    if not text:
        return ""
    lines = text.split("\n")
    cleaned_lines = []
    for line in lines:
        if line.strip().isdigit():
            continue
        if len(line.strip()) < 10 and line.strip():
            continue
        cleaned_lines.append(line)
    cleaned_text = "\n".join(cleaned_lines)
    # Preserve paragraph breaks (\n\n). Collapse single-line whitespace
    # runs, but not the paragraph separators that segment_content
    # depends on. See CRITIQUE-r1-cycle2.md #C2-5.
    paragraphs = cleaned_text.split("\n\n")
    paragraphs = [" ".join(p.split()) for p in paragraphs if p.strip()]
    cleaned_text = "\n\n".join(paragraphs)
    cleaned_text = cleaned_text.replace("- ", "")  # de-hyphenate
    return cleaned_text
```

Then add a test that asserts `segment_content(clean_text(<known multi-paragraph PDF>)) > 1`.

This is a M-series fix, not strictly R1 — but R1 is the milestone that makes it consequential. Recommend flagging into R2's prep work.

**NB:** This is a real find — the kind of cycle-2 issue that justifies the loop. But the fix touches M-code, so the Cycle 2 batch may want to defer to a separate "R2 prep" commit.

---

### Finding #C2-6 — `db.get(Chunk, cid)` in the rollback path: race with concurrent deletes

**Severity:** Low
**Category:** Concurrency (BC) — theoretical; v1 single-user
**Reviewer:** BC

**What the code does:**

`paper_service.py:136-139`:

```python
for cid in chunk_ids:
    persisted = db.get(Chunk, cid)
    if persisted is not None:
        persisted.embedding_status = "failed"
```

The `if persisted is not None` guard protects against the chunk being deleted *between* the rollback and the re-fetch. In single-user v1 this is a paranoia branch. In multi-user v1.5, it's correct behavior.

But: what if `persisted is None` for one chunk but not others? The current code silently skips the missing one. The remaining chunks get marked failed. No log, no warning. If a future v1.5 audit asks "why is chunk 47 still pending after a documented failure?" the answer ("someone deleted the parent paper between commits") is impossible to recover.

**The improvement:**

Add a log line at minimum:

```python
for cid in chunk_ids:
    persisted = db.get(Chunk, cid)
    if persisted is None:
        logger.warning("Chunk %d vanished between rollback and re-fetch; ignoring.", cid)
        continue
    persisted.embedding_status = "failed"
```

Minor; informational.

---

### Finding #C2-7 — `tests/api/test_papers.py` doesn't assert response shape for the PDF branch under the new `Union` response_model

**Severity:** Low-medium
**Category:** Test coverage (FE/BC)
**Reviewer:** BC, AD

**What the code does:**

After Cycle 1 #2's fix, `POST /papers/` has `response_model=PaperResponse | PaperBibUploadResponse`. The PDF tests assert `payload["source"] == "upload"` and the like — fields that ONLY exist on the single-shape `PaperResponse`. That's good coverage by accident: if FastAPI ever mis-dispatched and serialized a PDF response through `PaperBibUploadResponse`, the assertion `payload["source"]` would fail with `KeyError`.

But: there's no explicit test that the PDF branch *doesn't* surface as `{items, total, parse_warnings}` — only that the `source` field is present. A subtle bug (e.g. an empty PaperBibUploadResponse with `items: [paperdict]` where `paperdict.source == "upload"`) would still pass.

**The improvement:**

Add a one-line assertion to the PDF happy-path test:

```python
def test_upload_pdf_creates_paper_chunks_and_embeddings(...):
    ...
    payload = resp.json()
    # PDF path returns the singular shape, NOT PaperBibUploadResponse.
    # If this ever flips, the union response_model dispatch is broken.
    assert "items" not in payload, f"PDF response should be singular: {payload}"
    assert "parse_warnings" not in payload
    ...
```

---

### Finding #C2-8 — `PaperBibUploadResponse.items` field uses `list[PaperResponse]` but route returns `list[dict]`

**Severity:** Low
**Category:** Type fidelity (AD)
**Reviewer:** AD

**What the code does:**

`backend/db/schemas.py`:

```python
class PaperBibUploadResponse(BaseModel):
    items: list[PaperResponse]
    total: int
    parse_warnings: list[str] = []
```

`backend/api/v1/papers.py:83-86`:

```python
return {
    "items": [_paper_to_response(db, p) for p in papers],
    "total": len(papers),
    "parse_warnings": parse_warnings,
}
```

`_paper_to_response` returns `dict[str, Any]` — Pydantic v2 model_validate coerces that dict into `PaperResponse` at serialization time, so the wire format is correct. But the route code's type contract is "dict-shaped".

This is the same dict-vs-Pydantic instance pattern Cycle 1's CRITIQUE-r1.md #15 flagged — survived Cycle 1 unfixed (not in the priority tier, fair). Cycle 2 inherits it.

**The improvement:**

Same as Cycle 1's #15 — return Pydantic instances throughout, not dicts. Skip for now (not introduced by Cycle 1, not blocking).

---

### Finding #C2-9 — `parse_warnings` strings contain bib ID values which may be user-supplied; no sanitization

**Severity:** Low
**Category:** Security / Output sanitization (BC, FE)
**Reviewer:** BC

**What the code does:**

`paper_service.py:281`:

```python
warnings.append(f"Entry {entry.get('ID', '?')} has no title; skipped")
```

`entry.get('ID')` is whatever string appeared between `@type{...,` in the user's `.bib` file. There's no escaping. A pasted `.bib` like:

```
@misc{<img src=x onerror=alert(1)>, author={x}}
```

produces `"Entry <img src=x onerror=alert(1)> has no title; skipped"`. The frontend currently sets this as the `ErrorBanner`'s `message` prop. If `ErrorBanner` renders that prop as `innerHTML` or unescaped HTML, we have stored XSS. Let me check:

<- Need to verify `ErrorBanner` rendering behaviour ->

**Looking at the codebase, React's default rendering of `{message}` JSX-escapes the string** — so this is safe by default. Confirming: the Cycle 1 #2 fix's `setError(`Imported ... ${warnings.join('; ')}`)` is rendered by React inside `<ErrorBanner message={...}>`, which uses `{message}` (auto-escape). No XSS. Mark as informational, not a real bug.

**Why it matters:**

- For v1, no action. React's default escape protects us.
- For any future change to `ErrorBanner` (e.g., adding markdown rendering, or `dangerouslySetInnerHTML`), this would suddenly become an XSS vector. Add a comment near the warnings construction noting the assumption.

**The improvement:**

In `paper_service.py`, add a one-line comment:

```python
# Warnings include user-supplied bib IDs verbatim. Safe to render in
# React because JSX auto-escapes — DO NOT switch ErrorBanner to
# dangerouslySetInnerHTML without sanitizing this.
```

Or, defensively, truncate/sanitize IDs:

```python
safe_id = (entry.get('ID') or '?')[:50]
warnings.append(f"Entry {safe_id!r} has no title; skipped")
```

The `!r` produces a quoted-and-escaped representation, defusing any potential injection if the rendering layer ever changes. Marginal cost; meaningful defense-in-depth.

---

### Finding #C2-10 — `frontend/src/pages/LibraryPage.tsx` calls `setError` for successful upload-with-warnings → "error" semantics are wrong

**Severity:** Low-medium
**Category:** UX (FE) — INTRODUCED by Cycle 1 fix to #2/#6
**Reviewer:** FE

**What the code does:**

`LibraryPage.tsx:240-244`:

```tsx
if (warnings.length > 0) {
  setError(
    `Imported ${data.total ?? 0} paper${data.total === 1 ? '' : 's'}; ` +
      `${warnings.length} entr${warnings.length === 1 ? 'y' : 'ies'} skipped: ` +
      warnings.join('; '),
  );
}
```

A user uploads a `.bib` with 50 entries; 1 has no title. The user successfully imports 49 papers. The page shows an `ErrorBanner` (red, "error" semantics) saying "Imported 49 papers; 1 entry skipped: ..."

That's a category error: the operation **succeeded**. Surface it as a *warning* or *info*, not as a UI error. The `ErrorBanner` component (checking via the test code) has a `variant` prop — let me verify.

Looking at the test:

```tsx
<ErrorBanner message={error} variant="error" onDismiss={...} />
```

`variant="error"` is hard-coded. The component supports other variants (the existence of `variant` as a prop implies it). A warning-variant variant would be more appropriate.

**Why it matters:**

- Visual: a red "error" banner for a partial-success import is misleading. The user will think the import failed and try again.
- Discoverability: warnings *and* errors share the same surface, but errors are red-coded by convention. If the user dismisses the banner thinking "ok, that was a 'no-title' issue, my 49 papers are fine," they've lost the warning forever — no archive.

**The improvement:**

1. Introduce a `warning: string | null` state alongside `error`:

```tsx
const [warning, setWarning] = useState<string | null>(null);
```

2. In the upload success handlers, route warnings to `setWarning`, errors to `setError`.

3. Render two `ErrorBanner` instances (or one with switchable variant):

```tsx
{error && <ErrorBanner message={error} variant="error" onDismiss={() => setError(null)} />}
{warning && <ErrorBanner message={warning} variant="warning" onDismiss={() => setWarning(null)} />}
```

(Verify `ErrorBanner` supports `variant="warning"`.)

---

### Finding #C2-11 — Existing R1 test `test_upload_empty_pdf_returns_400` doesn't cover the OCR-hint message (Cycle 1 #8 deferred)

**Severity:** Informational
**Category:** Test coverage (BC)
**Reviewer:** BC

**What the code does:**

Cycle 1's #8 (PDF 400 with no OCR hint) was NOT in the priority tier and was correctly deferred. The existing test `test_upload_empty_pdf_returns_400` asserts only that a 400 is returned, not the message content.

If/when Cycle 3+ ships the OCR hint, the test will need updating to assert the message — but for now, the test is correct. Just noting that Cycle 1's deferral is consistent.

No action.

---

## Cross-reviewer notes

- **#C2-1 is the most important finding** — it's a Cycle-1-introduced gap (untested rollback path), exactly the kind of "Cycle 2 catches what Cycle 1 missed" issue the loop exists for.
- **#C2-3 is the second-most important** — Cycle 1 fixed warnings handling on one of two `.bib` paths, leaving the file-picker path uncovered.
- **#C2-5 is the highest absolute severity** but is INHERITED from M-series, not introduced by R1 — fixing it requires touching `pdf_processor.py` and adds risk to non-R1 code. Flag for R2 prep.
- **#C2-2 is a real but minor transmutation** of #1: Cycle 1 traded silent drift for loud drift. Loud is better.
- The rest are minor polish / informational.

## Summary table

| # | Finding | Severity | Category | Cycle 1 relation | Reviewer(s) |
|---|---------|----------|----------|------------------|-------------|
| C2-1 | `_embed_and_store_chunks` rollback path untested | Medium-high | Robustness | INTRODUCED | BC, SI |
| C2-2 | Literal["upload","bib","manual"] rejects future 'zotero' | Medium | Schema | INTRODUCED | SI, AD |
| C2-3 | File-picker `.bib` upload drops parse_warnings | Medium | Frontend UX | INTRODUCED | FE, AD |
| C2-4 | bibtexparser dead-config line | Low | Cleanup | Pre-existing, untouched | BC |
| C2-5 | `clean_text` destroys paragraph breaks → 1 chunk/paper | High (R2-latent) | Algorithm | Pre-existing | BC |
| C2-6 | `db.get(Chunk, None)` race log gap | Low | Concurrency | INTRODUCED | BC |
| C2-7 | No assertion that PDF path doesn't dispatch to bib response | Low-medium | Test coverage | INTRODUCED | BC, AD |
| C2-8 | `PaperBibUploadResponse.items` type vs dict route return | Low | Type fidelity | Pre-existing | AD |
| C2-9 | `parse_warnings` strings contain user-supplied bib IDs | Low (informational) | Security | INTRODUCED | BC |
| C2-10 | "Error" banner for successful-with-warnings import | Low-medium | UX | INTRODUCED | FE |
| C2-11 | `test_upload_empty_pdf_returns_400` doesn't cover OCR hint | Info | Test coverage | Cycle 1 deferred | BC |

**Cycle-2 priority for `/critique-fix`:** address #C2-1 (the untested rollback path is the real Cycle-2 catch), #C2-3 (file-picker `.bib` warnings drop), #C2-7 (one-line test assertion). #C2-2 + #C2-10 are next-tier polish. #C2-5 is a separate (M-series) commit. #C2-4, #C2-6, #C2-8, #C2-9 can be a single small cleanup batch.
