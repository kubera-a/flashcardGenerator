# FINAL-CRITIQUE — flashcardGenerator improvement loop M1–M7

**Scope:** cumulative review of `eb6caab..HEAD` (loop start → `080f180`). Review-only — no fixes applied, no agents spawned for action. Four lenses applied directly: (a) cross-milestone consistency, (b) documentation vs. code drift, (c) test quality holism, (d) production-readiness gaps that survived the loop.

**Verification baseline (re-run during this review):** backend `pytest -q` → `137 passed, 1 xfailed`. Backend tooling, frontend bundle, and lint were all clean per the M7 cycle-2 review.

---

## Summary

The loop landed seven well-staged milestones with disciplined verification artifacts (REVIEW-mN files, two CRITIQUE cycles per frontend pass) and a strong test floor (137 backend + 44 frontend tests). The high-leverage refactors actually delivered — JSON-extraction is now one helper, retries are tenacity-bounded, model literals live in `config/settings.py`, and `backend/main.py` wires `dictConfig` at module load. The most consequential gaps are not in the code but in the **descriptive documents that aged out under the changes the loop made**: ADR 0001, learning-doc 02, and ROADMAP.md still describe the pre-refactor world. There is also one substantive code finding — the tenacity retry policy silently misses three Anthropic transient error types (`OverloadedError`, `ServiceUnavailableError`, `DeadlineExceededError`) that REVIEW-m2 explicitly flagged but M2 did not implement. The "Elevate" deferred items have a partial durable home (per-milestone REVIEW Section 12 tables for M4, M5; ROADMAP Knowledge Map "Elevate" entries) but no consolidated index — a future-contributor reading the repo top-down would have to assemble it from six places. Total findings: 11 (1 high, 5 medium, 5 low).

---

## Findings (ranked by severity, then loop-cumulative impact)

### 1. ROADMAP.md Status table still shows every milestone as "Not started"

**Severity:** medium-high (single-most-prominent stale doc)
**Lens:** doc-vs-code drift
**Location (doc):** `ROADMAP.md:417-425` (the Status table) and `ROADMAP.md:289-293, 309-315, 330-335, 350-355, 372-376, 392-395, 409-412` (every milestone's `- [ ]` acceptance checkboxes — none flipped to `[x]`).
**Location (code):** the milestones are demonstrably complete in `git log eb6caab..HEAD` (37 commits) and verified by `137 passed, 1 xfailed`.

A new contributor opening `ROADMAP.md` first sees `| 1. Architectural documentation | Not started | ... |` for all seven rows. The `## Revision Log` (line 427) has exactly one entry — the initial creation on 2026-05-09 — even though every milestone closed in the days after. The acceptance-criteria checkboxes in each milestone definition are also unticked. This is the loop's most visible drift: the ROADMAP claims nothing has happened.

**Fix:** flip the seven Status rows to "Complete" with a closing-commit SHA per row; tick the per-milestone acceptance checkboxes (or strike a line through them); add seven Revision Log lines (one per milestone) pointing at the REVIEW-mN.md file as the durable record. Rough one-pass edit; ~30 minutes.

---

### 2. tenacity retry policy misses three Anthropic transient error types that REVIEW-m2 explicitly named

**Severity:** medium (real reliability gap that contradicts the milestone's stated goal)
**Lens:** cross-milestone consistency, production-readiness
**Location (code):** `modules/llm_interface.py:53-68` — the `_RETRY_LLM` decorator's `retry_if_exception_type` tuple lists `(anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.InternalServerError, openai.RateLimitError, openai.APIConnectionError, openai.InternalServerError)`.
**Location (doc):** `REVIEW-m2-llm-interface.md:18, 282` and `learning-docs/best-practices/02-typed-exceptions-over-string-matching.md:27` and `:97-107`.

Three Anthropic exceptions are *siblings* of `InternalServerError` in `APIStatusError`'s subtree, not subclasses of it (verified empirically against the installed SDK): `OverloadedError` (HTTP 529), `ServiceUnavailableError` (HTTP 503), and `DeadlineExceededError` (HTTP 504). All three are exactly the textbook "retry the request" cases. None are caught by the current decorator — they propagate immediately. `OverloadedError` was specifically named in REVIEW-m2-llm-interface.md:18 ("Anthropic's `OverloadedError` and any future re-wording of 'Rate limit exceeded' silently break the retry path"), and the discussion at line 282 even acknowledged the broader form was the production-correct one — but the code went with the narrower form. Note also that these classes are not in the public `anthropic` namespace (only `from anthropic._exceptions import OverloadedError`), so even adding them is an ergonomics paper-cut.

**Fix:** add `anthropic.APIStatusError` (and check `e.status_code in {429, 503, 504, 529}` via tenacity's `retry_if_exception` predicate), or import the three concrete classes from `anthropic._exceptions` and append to the tuple. Two-line change plus one new test in `tests/test_llm_interface.py` mirroring the existing rate-limit-retry tests.

---

### 3. learning-docs/02-two-ingestion-paths.md is a snapshot of pre-M2/pre-M3 code

**Severity:** medium (the file is named in ARCHITECTURE.md:332 as a recommended starting point for new contributors)
**Lens:** doc-vs-code drift
**Location (doc):** `learning-docs/02-two-ingestion-paths.md:32, 37, 47, 67, 91, 96, 97, 106, 113, 121, 131`.
**Location (code):** every line number listed below has shifted.

Specific drift cases verified:
- doc `:32` says `_call_anthropic_with_pdf` lives at "line 230" — actual line is `modules/llm_interface.py:347`.
- doc `:32` says `generate_structured_from_pdf` lives at "line 361" — actual line is `modules/llm_interface.py:470`.
- doc `:37` quotes `_encode_pdf_to_base64` at `# llm_interface.py:216`, body using `with open(pdf_path, "rb") as f: f.read()` — but the code at `modules/llm_interface.py:334-344` now uses `Path(pdf_path).read_bytes()` (post-M2 phase 5 simplify, commit `7b2050f`).
- doc `:67` shows `model=params.get("model", "claude-sonnet-4-5-20250514")` — but the M3 deliverable was the explicit removal of every `params.get(... , "<literal>")` fallback. The current code (`modules/llm_interface.py:237, 405, 606`) uses `params["model"]` with no default, exactly as ROADMAP M3 acceptance criterion 3 demanded. The doc still shows the anti-pattern as if it were current.
- doc `:97` carries the inline `from modules.pdf_processor import PDFProcessor # inline import — M2 will move to top` — M2 already did this (`modules/llm_interface.py:33`).
- doc `:121, 131` say `generate_structured_from_markdown` and `_call_anthropic_with_images` are at lines 522 and 461 — actual lines are 615 and 560.
- doc `:106` says `CHUNK_SIZE` is in `config/settings.py` line 84 — actual is line 128.

The doc is naming six functions that did move and quoting code that has been refactored away. A reader trusting it will write tests against an interface that no longer exists.

**Fix:** the doc reads as a one-shot snapshot from before the refactors landed; the cleanest fix is to delete the line-number citations entirely (functions can be located by grep), and replace the inline code snippets with one-line summaries plus a pointer to the function's current name. Alternatively, regenerate the line numbers from the current tree and remove the "M2 will move to top" forward-looking commentary.

---

### 4. ADR 0001 still describes the pre-M2 anti-pattern as "the current state"

**Severity:** medium
**Lens:** doc-vs-code drift
**Location (doc):** `docs/decisions/0001-llm-provider-strategy.md:42, 44, 57`.
**Location (code):** `modules/llm_interface.py:53-68` (retry policy), `:90-159` (`_extract_json_from_response` helper).

ADR 0001's "Negative" consequences section still lists, as live problems:
- "each `_call_*` method has its own retry policy (currently a hand-rolled `time.sleep(5)` + recursive call on rate-limit), its own error branching" — the recursion was removed by M2, replaced with the `_RETRY_LLM` decorator. There is now exactly *one* retry policy.
- "JSON-fence-stripping logic is repeated three times (`generate_structured_*` methods each have their own). A shared `_extract_json_from_response` helper is on the M2 punch list." — the helper exists at `modules/llm_interface.py:90-159` and is called by all three `generate_structured_*` methods.
- "References ROADMAP § Milestone 2 — the refactor that will tighten this abstraction without changing the dual-provider rationale" — the refactor has happened.

This contradicts the M1 spec's stated discipline ("ADRs document the *current* state and rationale"). Anyone reading the ADR top-to-bottom comes away with an inaccurate picture of the LLMInterface's current shape.

**Fix:** rewrite the two stale "Negative" bullets in past tense ("had its own retry policy until M2 introduced the shared `_RETRY_LLM` decorator") and add a short "Update — M2/M3 (2026-05-09)" subsection noting which negatives were retired by which milestone. The "Out of scope today, deferred to ROADMAP Elevate" subsection (line 47) is still correct and can stay.

---

### 5. ADR 0002 references "M2/M3 punch list" for a fix that is in neither M2 nor M3

**Severity:** low-medium
**Lens:** doc-vs-code drift
**Location (doc):** `docs/decisions/0002-native-pdf-default.md:23` — "Pre-upload validation is on the M2/M3 punch list."
**Location (code):** no PDF-size pre-upload validation exists in `backend/api/v1/sessions.py` or `backend/services/pdf_service.py` post-loop.

Neither M2's spec (LLM-interface refactor) nor M3's spec (config centralization) included pre-upload PDF size validation. The reference is forward-looking from the ADR's pre-M2 vantage point but no longer accurate — and the actual gap (no auto-fall-back when a PDF exceeds Anthropic's limits) remains unfixed and unrecorded as deferred. ADR 0004:50 has the same shape: "(M5/M7 will likely add OpenAPI-driven type generation.)" — neither M5 nor M7 added this.

**Fix:** strike the "M2/M3 punch list" / "M5/M7 will likely add" parentheticals from both ADRs; either move them to a "still deferred" appendix or to the ROADMAP "Elevate" section as a new naive-first item.

---

### 6. App-level `QueryClient` is constructed with no defaults, but tests use a strict-defaults helper

**Severity:** low-medium (deferred per M7 review-loop's own listing, but the durability story is thin)
**Lens:** test quality holism, production-readiness
**Location (code):** `frontend/src/App.tsx:10` — `const queryClient = new QueryClient();` (zero options).
**Location (code, contrast):** `frontend/src/test/render-with-providers.tsx:33-46` — `createTestQueryClient` disables `retry`, `gcTime`, `refetchOnWindowFocus`, `refetchOnReconnect`, `refetchOnMount`, `refetchInterval` and sets `mutations: { retry: false }`.

Tests run against a deliberately quiet client, but production runs against TanStack Query's defaults — which include three retries on failed queries with exponential backoff (so a failing endpoint produces user-visible latency before the error banner shows), and `refetchOnWindowFocus: true` (so blurring/focusing the tab triggers refetch on every active query). The tests therefore can't catch behaviors that depend on these defaults — e.g., the "showError on rejection" path may fire later in production than the test expects, and a flaky network may produce different banner text in production than in tests. This is named in CRITIQUE-m7-cycle2.md (Finding #7) but not in any REVIEW-mN.md durable index.

**Fix:** define one shared `createAppQueryClient()` in `frontend/src/api/client.ts` (or similar), used by both `App.tsx` and `render-with-providers.tsx`. Different option presets are still fine — but the divergence becomes intentional rather than accidental.

---

### 7. ReviewHeader has 14 props; the deferral note lives only in REVIEW-m7

**Severity:** low (deferred is defensible; record durability is the issue)
**Lens:** production-readiness, doc-vs-code drift
**Location (code):** `frontend/src/pages/review/ReviewHeader.tsx:5-21`.
**Location (doc):** `REVIEW-m7-frontend-polish.md:85` (the only mention).

ReviewHeader carries paired `is*` (pending) + `on*` (callback) booleans for six actions plus session/hasImages/ankiStatus/pendingCardIds. CRITIQUE-m7.md:197-211 surfaces the same finding under a sharper framing ("the parallel `is*` + `on*` arrays" suggest a `useMutation` shape, not a discrete-prop API). The CRITIQUE called for the deferral; REVIEW-m7 captured it in one bullet ("worth a sibling `<ReviewActions>` component"); but neither the ROADMAP "Elevate" section nor a NEXT-STEPS file records it. If a future contributor never opens REVIEW-m7-frontend-polish.md, this surfaces only by re-discovering it.

**Fix:** add an "Elevate (deferred during M7)" subsection to the ROADMAP Knowledge Map, listing this and the other M7-cycle-2 deferrals (CardEditor's four `useState` hooks vs `useReducer`, `window.confirm` UX in HomePage and ReviewHeader, UploadPage's dual error-display). One paragraph per item; ROADMAP becomes the index.

---

### 8. session_service.py is untested and the ARCHITECTURE.md mention of "currently 867 lines" is now load-bearing context

**Severity:** low (M5 documented this gap; mostly a record-keeping note)
**Lens:** test quality holism, doc-vs-code drift
**Location (code):** `backend/services/session_service.py` (still exactly 867 lines — verified by `wc -l`).
**Location (doc):** `ARCHITECTURE.md:163`, `REVIEW-m5-tests.md:540-548, 593-595`.

`session_service.py` is the orchestrator (`process_pdf_and_generate_cards`, `process_markdown_and_generate_cards`, `continue_generation`, `finalize_session`, the two `_process_with_*` branch helpers, plus chunking and batching). Every other backend service has tests; this one has zero. M5 explicitly carved it out as a "residual gap" (REVIEW-m5-tests.md:35, 76, 544, 595). The cumulative result: the *single largest* code path in the backend — the one that wires the LLM mocks all the other tests use — has zero direct test coverage. End-to-end ingestion (PDF upload → preview → generate → review → export) similarly has no integration test (it's tested at the per-layer mock seam, never end-to-end).

The loop did the right thing by deferring this — chasing 80% coverage on 867 lines would have ballooned M5. The finding is meta: the gap is documented in REVIEW-m5 Section 12 with a recommended "M5.5 or decompose first" trigger, but the ROADMAP itself doesn't list M5.5. The ARCHITECTURE.md description still calls out the file's size as a notable fact, implying it should be split — but no milestone for that exists.

**Fix:** add an "M5.5: session_service decomposition + tests" entry to ROADMAP under Milestones (or a new "Future milestones" section), pointing at REVIEW-m5-tests.md:540 for the existing analysis. No code change.

---

### 9. Mock factories in conftest don't model real SDK response shapes that other tests assume

**Severity:** low (currently working; brittle to future SDK shape changes)
**Lens:** test quality holism (across tests, not within one file)
**Location (code):** `tests/conftest.py:179-187` (Anthropic mock), `:206-217` (OpenAI mock).

The default Anthropic mock returns `MagicMock(content=[MagicMock(text='{"cards": [{"front": "Q?", "back": "A."}]}')])`. The default OpenAI mock returns `MagicMock(choices=[MagicMock(message=MagicMock(content='{"cards": [...]}'))])`. Both shapes are minimal — they cover only `response.content[0].text` (Anthropic) and `response.choices[0].message.content` (OpenAI). The conftest docstring at line 197-204 already calls out this limit ("Modern OpenAI responses can also carry `message.tool_calls` (tool-use) or `message.refusal` (safety) fields"). But it's only mentioned for OpenAI; Anthropic is increasingly using `tool_use` and `thinking` blocks too, and a future SDK bump that returns those by default will silently change `content[0]`'s shape. No test currently exercises a mixed-block Anthropic response; if a backend service ever starts dispatching on `content[i].type`, tests will pass against a fixture that no longer matches reality.

**Fix:** extend the conftest docstring to cover the Anthropic shape limitation symmetrically (it currently mentions OpenAI only). When/if the backend starts using non-text content blocks, add a fixture variant. No urgent action.

---

### 10. CRITIQUE-m6-style and CRITIQUE-m7-style follow-ups exist; no consolidated deferred-items index

**Severity:** low (informational)
**Lens:** doc-vs-code drift, production-readiness durability
**Location (doc):** scattered across `CRITIQUE-m6.md`, `CRITIQUE-m7.md`, `CRITIQUE-m7-cycle2.md`, `REVIEW-mN.md` Section 12 / "Production deltas" tables, ROADMAP Knowledge Map "Elevate" entries.

Counting deferred items across the loop:
- ROADMAP "Elevate" lists 3: Strategy-pattern provider, `pydantic_settings`, `structlog`.
- REVIEW-m4 Section 12 / Section 13 list 3 more: `import-linter` enforcement, log rotation, lazy `%`-formatting.
- REVIEW-m5 Section 12 / 13 list 9 more: `session_service.py` tests, `images.py` route tests, `prompts.py` route tests, `sessions.py` upload-route tests, `export.py` AnkiConnect-route tests, `anki_connect.py` mock tests, `anki_integration.py` tests, `markdown_processor.py` tests, `pdf_image_extractor.py` tests, `datetime.utcnow()` migration, CI coverage gate.
- CRITIQUE-m7-cycle2 lists ~8: ReviewHeader split, CardEditor `useReducer`, `window.confirm` UX, UploadPage dual error-display, `<select>` typing trap, `prevCardKey` collision risk, etc.
- REVIEW-m7 lists 5 more in "What the upcoming review-loop agent should look at first."

Total: approximately 30+ deferred items, distributed across six different document sections, each with their own format. There is no single index. A new contributor asking "what should I work on next?" has to skim ROADMAP, REVIEW-m4, REVIEW-m5, REVIEW-m6, REVIEW-m7, CRITIQUE-m6, CRITIQUE-m7, and CRITIQUE-m7-cycle2 to reconstruct the list.

**Fix:** create `NEXT-STEPS.md` or extend ROADMAP with a "## Deferred items (cumulative)" section that imports and tags each deferral with `(loop: M4 / Section 12)` etc. ~1 hour of mechanical extraction, durable for the next contributor. The "What's deferred — durable record" appendix at the bottom of this critique is a draft.

---

### 11. ADR 0004 cross-reference points at `backend/main.py:52-63` for CORS — actual lines are 67-73 post-M3

**Severity:** trivial (line-number drift)
**Lens:** doc-vs-code drift
**Location (doc):** `docs/decisions/0004-frontend-stack.md:68`.
**Location (code):** `backend/main.py:64-73` (the CORS comment + `add_middleware` block).

The ADR predates M3's CORS-from-settings refactor. The block moved by ~14 lines.

**Fix:** update the line range; or remove the line numbers and let `grep CORS backend/main.py` be the locator. Two-character edit.

---

## What's solid

The loop's strongest aspects (these are what make the drift findings above relatively cheap to fix — the bones are sound):

- **Bounded retry actually delivered.** The pre-M2 recursive `time.sleep(5)` is gone; tenacity bounds attempts to 5 with exponential jitter and total wall time ~30s on full failure. The retry policy is observable (`before_sleep_log`) and tested (13 retry-related tests in `test_llm_interface.py`, including rate-limit-then-success and rate-limit-exhausted paths for both providers).
- **JSON extraction has one home with a real bugfix.** `_extract_json_from_response` at `modules/llm_interface.py:90-159` replaces three duplicated blocks and fixes the multi-fence truncation bug that was the actual M2 motivation. The three-tier fallback (bare load → fence regex → outermost-brace) is documented and tested.
- **Config centralization is complete.** `grep "os.getenv" backend/ modules/ utils/` returns zero hits — `os.getenv` lives only in `config/settings.py`. Every variable in `.env.template` is consumed somewhere. Model literals exist nowhere outside settings.
- **Logging wires correctly.** `dictConfig(LOGGING_CONFIG)` runs at module load in `backend/main.py:21` (before any logger resolves), `logs/app.log` exists and grows, and there are zero `print()` calls left in `backend/`, `modules/`, or `utils/`. The fix for the original M4 motivation ("`LOGGING_CONFIG` exists but is unwired") is durable.
- **Test infrastructure is well-considered.** The conftest's `set_test_api_keys` double-patches both `config.settings` and `modules.llm_interface` (correctly, given how the import binds names) and is guarded by a dedicated invariant test (`test_conftest_invariants.py`). The `no_real_sleep` autouse fixture saves ~15s per retry test. The `StaticPool + check_same_thread=False` SQLite fix in `db_engine` is documented inline. The `patch_session_local` factory consolidates a previously-repeated pattern.
- **Per-route ErrorBoundary placement is correct.** The M7 cycle-1 regression (whole-router `key={pathname}` causing every same-route navigation to unmount) was caught by CRITIQUE-m7-cycle2 and fixed properly: `<Route element={<ErrorBoundary><Page/></ErrorBoundary>}>` per route preserves component state across same-route param changes.
- **`imagesApi.getImageUrl` encoding asymmetry is closed.** Both helpers now `encodeURIComponent` consistently — the M6-deferred Finding #14 was actually delivered in M7.
- **The frontend Suspense / ErrorBoundary concern from the brief is moot.** No `<Suspense>` boundaries or `React.lazy` usage exists anywhere in the frontend, so "ErrorBoundary outside Suspense" doesn't apply — the boundary catches what it needs to.
- **Module boundaries hold.** The three greps documented in `ARCHITECTURE.md:300-313` (`fastapi`/`backend.*`/`sqlalchemy` in `modules/`) all return zero hits as of M4. The boundary is real, audited, and the audit is reproducible by anyone.
- **REVIEW-mN files are detailed and reproducible.** Each one has Status / Motivation / Goals / Pre-execution spec / Approach / Verification logs / Production deltas / Consequences. They are the durable record of what happened — and where they fall down (the deferred-items dispersion above), it's not for lack of effort within any single REVIEW.

---

## What's deferred — durable record (draft index)

Compiled from ROADMAP "Elevate" + REVIEW-mN Section 12 + CRITIQUE-m{6,7,cycle2}. SHA is the milestone-completion commit; "deferred at" reads "documented as deferred in".

### From M2 (LLM-interface refactor) — `7b2050f`
- **Provider-agnostic Strategy pattern (Protocol + per-provider class).** Deferred at: ROADMAP `:200-223`. Trigger: third provider added.
- **Custom `LLMError` / `LLMRateLimitError` exception wrappers.** Deferred at: `REVIEW-m2-llm-interface.md:39`. Trigger: M5 tests motivate the boundary.
- **Broader retry exception list (Anthropic `OverloadedError`, `ServiceUnavailableError`, `DeadlineExceededError`).** Implicitly deferred at: `REVIEW-m2-llm-interface.md:282`. **This is FINDING #2 in this critique** — the broader form was the production-correct one and was named, but not implemented.

### From M3 (config centralization) — `1f21579`
- **`pydantic_settings.BaseSettings`.** Deferred at: ROADMAP `:226-248`. Trigger: a config-typo bug causes pain.
- **Type validation at startup (currently `MAX_TOKENS=abc` raises only at LLM-call time).** Implicit in the BaseSettings deferral above.

### From M4 (CLI + logging cleanup) — `41ebb81`
- **`structlog` for structured backend logging.** Deferred at: ROADMAP `:251-273`. Trigger: log debugging becomes a bottleneck.
- **`import-linter` automated module-boundary enforcement.** Deferred at: `ARCHITECTURE.md:321-323`, `REVIEW-m4-cleanup.md:33, 114, 634`. Trigger: a multi-contributor team or a review-miss that introduces a violation.
- **Log rotation (`RotatingFileHandler` instead of `FileHandler`).** Deferred at: `REVIEW-m4-cleanup.md:569-575`.
- **Lazy `%`-formatting in log calls.** Deferred at: `REVIEW-m4-cleanup.md:518`.

### From M5 (backend tests) — `004f751`
- **`tests/services/test_session_service.py`.** Deferred at: `REVIEW-m5-tests.md:35, 76, 544, 595`. Trigger: dedicated M5.5 milestone, OR `session_service` decomposition first (recommended).
- **`tests/api/test_images.py` and `test_prompts.py`.** Deferred at: `REVIEW-m5-tests.md:36, 86, 596-597`. Trigger: frontend tests in M6 surface a regression in those routes.
- **`tests/api/test_sessions.py` upload routes** (currently 40.6% coverage on sessions.py). Deferred at: `REVIEW-m5-tests.md:590, 598`.
- **`tests/api/test_export.py` AnkiConnect routes** (currently 36.9% coverage on export.py). Deferred at: `REVIEW-m5-tests.md:590, 599`.
- **`tests/modules/test_anki_connect.py`** (33% incidental coverage). Deferred at: `REVIEW-m5-tests.md:546, 600`. Trigger: AnkiConnect surface change or a bug.
- **`tests/modules/test_anki_integration.py`, `test_markdown_processor.py`, `test_pdf_image_extractor.py`.** Deferred at: `REVIEW-m5-tests.md:600-601`.
- **`datetime.utcnow()` → `datetime.now(UTC)` migration** (currently suppressed via `filterwarnings`). Deferred at: `REVIEW-m5-tests.md:549`. Trigger: Python 3.13/3.14 makes `utcnow()` raise.
- **CI coverage gate (`pytest --cov-fail-under=70`).** Deferred at: `REVIEW-m5-tests.md:548, 564-571`. Trigger: CI lands.
- **Realistic test PDF fixtures (with bookmarks/text)** instead of `tmp_pdf`'s blank page. Deferred at: `REVIEW-m5-tests.md:547`.
- **`extract_chapters` / `_flatten_outline` coverage** (currently 0% — `pdf_service.py:60-91`). Deferred at: `REVIEW-m5-tests.md:608`.
- **`test_clean_text` xfail follow-through** — `clean_text`'s join-then-split bug. Deferred at: `tests/test_modules.py:47-48`, `REVIEW-m5-tests.md:603`.

### From M6 (frontend test scaffolding) — `0f0a057`
- **`getByLabelText(/.pdf|.zip/i)` query** — UploadPage file input has no label. Deferred at: `REVIEW-m6-frontend-tests.md:73-74` and forwarded to M7.
- **HomePage's "session-with-cards" branch test** — needs `SessionWithStats` fixture and `useNavigate` mock. Deferred at: `REVIEW-m6-frontend-tests.md:50-53`.
- **`vitest.workspace.ts` / `setupFilesAfterEach`** for `localStorage` + fetch-mock cleanup. Deferred at: `REVIEW-m6-frontend-tests.md:75-76`.

### From M7 (frontend polish, including cycle 1 + 2) — `080f180`
- **Split `<ReviewActions>` out of `ReviewHeader`** (14 props → ~3). Deferred at: `REVIEW-m7-frontend-polish.md:85` and `CRITIQUE-m7.md:197-211`.
- **`useReducer` FSM in `CardEditor`** (currently 4 separate `useState` hooks). Deferred at: `REVIEW-m7-frontend-polish.md:87`.
- **`window.confirm` UX in `HomePage` (delete-session) and `ReviewHeader` (batch-approve).** Deferred at: `frontend/src/pages/HomePage.tsx:194` and `frontend/src/pages/review/ReviewHeader.tsx:123`. No documented record beyond code; flagged in this critique.
- **Unified UploadPage error-display** (currently keeps both `error-message` div and `<ErrorBanner>`). Deferred at: `REVIEW-m7-frontend-polish.md:86`.
- **`<select>` typing trap** in CardEditor. Deferred at: `CRITIQUE-m7-cycle2.md:147-149`.
- **`prevCardKey` collision risk** (uses `\0` as separator; non-printing but still a string). Deferred at: `CRITIQUE-m7-cycle2.md:88-100`.
- **`QueryClient` defaults at app level.** Deferred at: `CRITIQUE-m7-cycle2.md:` (Finding #7) and `frontend/src/test/render-with-providers.tsx:30-32`. Flagged in this critique as Finding #6.
- **OpenAPI-driven type generation** (mentioned in `ADR-0004:50` as "M5/M7 will likely add" — neither did). No durable home; flagged in this critique.

### From the ADRs (descriptive deferrals)
- **Pre-upload PDF size validation** for Anthropic's 100-page / 32MB limit. Mentioned at: `docs/decisions/0002-native-pdf-default.md:23` as "on the M2/M3 punch list" — neither delivered. No durable home; flagged in this critique.

---

## Meta-observations on the loop itself

1. **Per-milestone REVIEW.md files were excellent for the milestone-in-flight; cumulative state across milestones suffered.** Each REVIEW-mN's Section 12 is a quality artifact. But there is no `INDEX.md` or rolled-up status. The ROADMAP — the natural index — was not updated as milestones closed.
2. **The CRITIQUE→fix→CRITIQUE-cycle2 pattern in M7 found a real regression (route-level state loss from `key={pathname}`). That's a strong outcome of the loop's process.** The first-pass CRITIQUE missed it; the second pass caught it; the fix is correct. That single round-trip justified the cycle-2 effort.
3. **The "deferred items live in REVIEW Section 12" convention is healthy per-milestone but not searchable across the loop.** A `NEXT-STEPS.md` (or a `## Deferred (cumulative)` section in ROADMAP) would close this without disrupting the per-milestone records.
4. **Doc-vs-code drift in this loop is concentrated in the docs that were written *before* the refactors landed** (ADR 0001, ADR 0002, ADR 0004, learning-doc 02). The docs written *after* the refactors (FLOW.md, ARCHITECTURE.md § 9, learning-docs/best-practices/01-07) are clean. The shape of the bug suggests a process insight: M1's commitment to "ADRs document current state" is undercut when M2-M4 then change that state — ADRs need a touch-up phase as part of each subsequent milestone, or an explicit "ADR refresh" step in the closeout.
5. **The "naive-first" / "production-now" framing in the Knowledge Map worked.** Every "naive-first" Elevate entry that was deferred has a clear trigger condition and a pointer to where production-grade looks like. The discipline kept the loop from over-engineering.
