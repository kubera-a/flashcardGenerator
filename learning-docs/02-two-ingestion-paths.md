# 02 — The Two Ingestion Paths

flashcardGenerator accepts two source-document shapes: **PDFs** and **markdown ZIPs with images**. Each splits again based on provider capability:

```
                            UPLOAD
                         /          \
                       PDF        MARKDOWN-ZIP
                      /    \           |
              Anthropic   OpenAI    Anthropic only
                  |          |          |
       _call_anthropic_with_pdf   text extract   _call_anthropic_with_images
            (native PDF)    (PDFProcessor)         (markdown_processor)
```

Three concrete code paths. If you blur them in your head, you'll write tests that don't actually exercise the paths they claim to, and you'll write documentation that lies. This document is the disambiguator.

---

## Why this matters

`ROADMAP.md` Milestone 1's M1 deliverable is "FLOW.md documents PDF-native, PDF-text-extracted, and markdown-ZIP paths with sequence diagrams." Three paths, three diagrams, in one file. Milestone 5 then asks for tests that "exercise rate-limit-then-success" and "native PDF branch selection" — you have to know which branch is which to mock the right thing.

A common failure mode for new contributors: they read `_call_anthropic_with_pdf` and `_call_anthropic_with_images` and assume both are used in the markdown path because both involve images. Wrong: the markdown path does not send a PDF document block at all, only individual image blocks plus text. Mixing this up has real consequences for how you think about Claude's billing and context window.

---

## Path A: PDF + Anthropic (native PDF mode)

Triggered when `session.llm_provider == 'anthropic'` and `metadata.use_native_pdf == True` (the default).

Code path: `session_service._process_with_native_pdf` → `LLMInterface.generate_structured_from_pdf` (line 470) → `_call_anthropic_with_pdf` (line 347).

What happens to the PDF:

```python
# llm_interface.py:334
def _encode_pdf_to_base64(self, pdf_path: str | Path) -> str:
    return base64.standard_b64encode(Path(pdf_path).read_bytes()).decode("utf-8")
```

The whole PDF is base64-encoded and sent as a `document` content block. Optionally, extracted images (via `pdf_image_extractor.py`) are appended as additional `image` blocks for visual grounding. Then a text block with the prompt:

```python
# llm_interface.py:372-411
content = [
    {
        "type": "document",
        "source": {
            "type": "base64",
            "media_type": "application/pdf",
            "data": pdf_data,
        },
    },
]
if images:
    for img_data, media_type in images:
        content.append({
            "type": "image",
            "source": {"type": "base64", "media_type": media_type, "data": img_data},
        })
content.append({"type": "text", "text": prompt})

response = self.client.messages.create(
    model=params["model"],
    system=system_prompt,
    messages=[{"role": "user", "content": content}],
    temperature=params["temperature"],
    max_tokens=params["max_tokens"],
    timeout=_LLM_TIMEOUT,
)
```

Post-M3 note: the per-call `.get("model", "claude-sonnet-4-5-...")` fallbacks were removed in favour of `params["model"]` once defaults moved into `config/settings.py:LLM_CONFIG`. The same change replaced inline `httpx.Timeout(600.0, connect=5.0)` constructions with the module-level `_LLM_TIMEOUT` sourced from `LLM_REQUEST_TIMEOUT_SECONDS` / `LLM_CONNECT_TIMEOUT_SECONDS`. If you see a `params.get("model", ...)` in a search hit, you're looking at git history, not current code.

**Trade-offs vs text extraction:**

- Pro: Claude sees the actual layout, charts, tables, figures. Quality is meaningfully better for technical documents.
- Pro: No extraction fidelity loss (no garbled equations, no scrambled multi-column reading order).
- Con: Hard limit at 100 pages and 32MB per request (Anthropic's limit; documented in README.md).
- Con: Higher token cost — each PDF page is roughly 1,500-3,000 tokens depending on content density.

The selected pages (`page_indices`) parameter is currently a no-op for native PDF — Claude sees the whole PDF either way. The `pass` statement at line 460 of `llm_interface.py` is a known limitation: only text-extraction path can pre-filter pages.

---

## Path B: PDF + OpenAI (text-extracted)

Triggered when `session.llm_provider == 'openai'`, OR when `use_native_pdf=False` was set on the session metadata.

Code path: `session_service._process_with_text_extraction` → `LLMInterface.generate_from_pdf` (line 414) → `PDFProcessor.process_pdf` → `LLMInterface._call_openai`.

What happens to the PDF:

```python
# llm_interface.py:451-468 (the "else" branch)
processor = PDFProcessor()
chunks, metadata = processor.process_pdf(str(pdf_path))
combined_text = "\n\n".join(chunks)
enhanced_prompt = f"{prompt}\n\nDocument content:\n{combined_text}"
return self.generate_completion(enhanced_prompt, system_prompt, **kwargs)
```

The PDF is parsed by `pdfminer.six`/`PyPDF2` (whichever `PDFProcessor` chooses), broken into chunks of `CHUNK_SIZE = 12000` characters (`config/settings.py:128`), joined with double-newlines, and stuffed into the user prompt. OpenAI sees only text.

(Note: the inline `from modules.pdf_processor import PDFProcessor` that used to live inside this branch was lifted to a module-level import during M2 — `modules/llm_interface.py:33`.)

**Trade-offs:**

- Pro: Works with any LLM, including providers that don't support documents natively.
- Pro: Cheaper — OpenAI's GPT-4 charges by token, not by page.
- Con: Loses figures, tables, equations, layout. PDFs heavy on diagrams generate poor cards.
- Con: The `chunks, metadata = processor.process_pdf(...)` chunking is approximate w.r.t. pages — the comment at line 456 says "page_indices specified, filter chunks (approximate by chunk index)" but the filtering is currently a `pass`. This is technical debt.

---

## Path C: Markdown ZIP + Anthropic (multimodal)

Triggered by `POST /api/v1/sessions/upload-markdown-zip`. The user uploads a ZIP containing one or more `.md` files plus `.png`/`.jpg`/`.gif`/`.webp` images.

Code path: `session_service.process_markdown_and_generate_cards` → `MarkdownProcessor.process_zip` → `LLMInterface.generate_structured_from_markdown` (line 615) → `_call_anthropic_with_images` (line 559).

What happens:

1. ZIP is unpacked under `data/.processing/extractions/<session_id>/`.
2. `MarkdownProcessor.process_zip` returns `(markdown_text, list_of_image_paths)`.
3. `LLMInterface.generate_structured_from_markdown` checks `if not self.supports_native_pdf(): raise ValueError("Image support requires Anthropic provider")` — explicit gatekeeping.
4. Each image path is encoded:

```python
# llm_interface.py:537
def _encode_image_to_base64(self, image_path: Path) -> tuple[str, str]:
    suffix = image_path.suffix.lower()
    media_types = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
    }
    media_type = media_types.get(suffix, "image/png")
    data = base64.standard_b64encode(image_path.read_bytes()).decode("utf-8")
    return data, media_type
```

5. Content blocks are images first, then text:

```python
# llm_interface.py:586-603
content = []
for img_data, media_type in images:
    content.append({"type": "image", "source": {...}})
content.append({"type": "text", "text": text_content})
```

The text content is the markdown text with the user prompt prepended. **No PDF document block** in this path.

**Why exists:**

Some users prefer authoring lecture notes directly in markdown (with embedded image refs like `![diagram](fig1.png)`) and zipping the result. This avoids the lossy PDF round-trip entirely. It's the highest-fidelity path because the user controls exactly what goes in — no PDF parser to mangle equations.

**Why Anthropic-only:**

OpenAI's chat completions API does support images via `image_url` in the chat format, but this codebase hasn't implemented that branch — `supports_native_pdf()` is currently overloaded to mean "supports document or image input," and that's only Anthropic's `messages.create` content-block format. A future expansion could add `_call_openai_with_images` and lift the constraint.

---

## Putting it together: which path runs, decided in three lines

```python
# session_service.py:99-103
if use_native_pdf and llm.supports_native_pdf():
    _process_with_native_pdf(db, session, llm, selected_pages)
else:
    _process_with_text_extraction(db, session, llm, selected_pages)
```

For markdown source:

```python
# session_service.py (markdown handler — abridged)
if not llm.supports_native_pdf():
    raise ValueError("Markdown ZIP requires Anthropic provider")
process_markdown_and_generate_cards(...)
```

The decision tree:

1. Is `source_type == 'markdown'`? → Path C (or fail if not Anthropic).
2. Is `provider == 'anthropic'` AND `use_native_pdf=True`? → Path A.
3. Otherwise → Path B.

Skip step 1 (treat all uploads identically) and you'll send markdown text as if it were PDF text and waste tokens on a markdown-stuffed-into-PDF-prompt. Skip step 2's `use_native_pdf` flag and you can never ablate native PDF for cost reasons.

### Worked example, end-to-end

User uploads `chapter3.zip` containing `chapter3.md` and `figure_1.png`, `figure_2.png` with Anthropic provider.

1. `POST /api/v1/sessions/upload-markdown-zip` saves the ZIP under `data/.processing/uploads/`.
2. `create_session(filename='chapter3.zip', source_type='markdown', llm_provider='anthropic')` returns id 102.
3. Background task `process_markdown_and_generate_cards(102)` opens DB, calls `MarkdownProcessor.process_zip(...)` which extracts to `data/.processing/extractions/102/` and returns the markdown string and `[Path('figure_1.png'), Path('figure_2.png')]`.
4. `LLMInterface.generate_structured_from_markdown(markdown_content, images=[...], prompt, output_format)`:
   - Encodes both images to base64.
   - Builds content `[image, image, text]`.
   - `client.messages.create(model='claude-sonnet-4-5-...', max_tokens=32768, ...)`.
5. Response comes back as ```json fenced JSON; we strip fences, `json.loads`, get list of cards with `[IMAGE: figure_1.png]` references.
6. Each card row inserted; session status flips to `ready`.
7. ReviewPage renders cards; the `renderWithImages` helper in `ReviewPage.tsx:7` rewrites `[IMAGE: figure_1.png]` to an `<img src=...>` pointing at `GET /api/v1/images/102/figure_1.png` (served from the extractions directory).

Now compare path A: same end state (cards in the DB), but:

- A PDF document block instead of two image blocks.
- Both path-A `_call_anthropic_with_pdf` (line 404) and `_call_anthropic_with_images` (line 605) now read `model=params["model"]` with the default supplied by `config/settings.py:LLM_CONFIG` — the per-call literal defaults that used to live in each method (and were the M3-target drift hazard) were removed when config centralization landed.

---

## Common Mistakes

- **Assuming `selected_pages` filters tokens in the native PDF path.** It doesn't — line 460 `pass` says so. Document this if you write tests.
- **Sending markdown via `_call_anthropic_with_pdf`.** Wastes tokens (markdown text gets put in a `document` block); sometimes silently truncated.
- **Reading `_call_anthropic_with_images` and thinking it's the PDF-with-images path.** That's `_call_anthropic_with_pdf` (which optionally accepts images). The two functions are similar enough that the duplication-is-a-real-bug doc (next) explains why M2 kept them separate (collapsing them safely turned out to require a bigger refactor than M2 covered).
- **Forgetting the markdown path is Anthropic-only.** Clicking "OpenAI" + uploading a markdown ZIP raises a `ValueError` deep in the LLM interface. The frontend should disable the option, but currently doesn't always.
- **Treating chunks-by-character (`CHUNK_SIZE = 12000`) as chunks-by-token.** It's character-based. A page of dense text is roughly 4,000 characters and ~1,000 tokens — chunks are larger than they look.

---

## References

- Anthropic PDF docs: https://docs.anthropic.com/en/docs/build-with-claude/pdf-support
- Anthropic vision/multimodal: https://docs.anthropic.com/en/docs/build-with-claude/vision
- pdfminer.six: https://pdfminersix.readthedocs.io/

Source files:

- `modules/llm_interface.py:347-412` (`_call_anthropic_with_pdf`)
- `modules/llm_interface.py:414-468` (`generate_from_pdf` dispatch)
- `modules/llm_interface.py:537-557` (`_encode_image_to_base64`)
- `modules/llm_interface.py:559-613` (`_call_anthropic_with_images`)
- `modules/llm_interface.py:615-693` (`generate_structured_from_markdown`)
- `modules/markdown_processor.py` (ZIP unpacking)
- `modules/pdf_image_extractor.py` (PyMuPDF figure extraction)
