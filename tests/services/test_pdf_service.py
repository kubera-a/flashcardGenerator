"""
Tests for `backend.services.pdf_service`.

PDF tests use the `tmp_pdf` fixture from conftest.py — a real, minimal
single-page PDF built via `PyPDF2.PdfWriter`. For tests that need
multi-page PDFs we build them inline using the same pattern.

`generate_page_thumbnails` requires `pdf2image` + the system `poppler`
binary, which CI runners may or may not have. Those tests are kept narrow
to verify error-paths only (graceful failure when poppler is missing or
the page has no rendering content) rather than exercise real rendering.
"""

from __future__ import annotations

import base64
import io

import pytest
from PyPDF2 import PdfReader, PdfWriter

from backend.services import pdf_service

# ---------- get_pdf_info ----------


def test_get_pdf_info_returns_page_count(tmp_pdf):
    info = pdf_service.get_pdf_info(tmp_pdf)
    assert info["page_count"] == 1
    assert info["file_size"] > 0
    # The blank PDF has no metadata; defaults are empty strings.
    assert info["title"] == ""
    assert info["author"] == ""
    assert info["chapters"] == []


def test_get_pdf_info_raises_for_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        pdf_service.get_pdf_info(tmp_path / "does_not_exist.pdf")


# ---------- extract_chapters / _flatten_outline ----------


def test_extract_chapters_returns_empty_for_no_outline(tmp_pdf):
    reader = PdfReader(str(tmp_pdf))
    chapters = pdf_service.extract_chapters(reader)
    assert chapters == []


# ---------- get_pages_for_chapters ----------


def test_get_pages_for_chapters_raises_when_pdf_has_no_chapters(tmp_pdf):
    """If the PDF has no chapter info, the service can't expand chapter
    indices and refuses with a clear error."""
    with pytest.raises(ValueError, match="no chapter information"):
        pdf_service.get_pages_for_chapters(tmp_pdf, [0])


def test_get_pages_for_chapters_expands_chapter_indices(tmp_path, monkeypatch):
    """Stub `get_pdf_info` so we can drive `get_pages_for_chapters` against
    a synthetic chapter list without needing a PDF that actually has
    bookmarks (creating one in pure Python is awkward)."""
    monkeypatch.setattr(
        pdf_service,
        "get_pdf_info",
        lambda _: {
            "chapters": [
                {"start_page": 0, "end_page": 2, "title": "ch1"},
                {"start_page": 3, "end_page": 5, "title": "ch2"},
                {"start_page": 6, "end_page": 6, "title": "ch3"},
            ]
        },
    )
    pages = pdf_service.get_pages_for_chapters(tmp_path / "x.pdf", [0, 2])
    assert pages == [0, 1, 2, 6]  # ch1 (0-2) and ch3 (6); deduped + sorted


def test_get_pages_for_chapters_ignores_out_of_range_indices(tmp_path, monkeypatch):
    monkeypatch.setattr(
        pdf_service,
        "get_pdf_info",
        lambda _: {"chapters": [{"start_page": 0, "end_page": 1, "title": "x"}]},
    )
    # Index 99 doesn't exist; just silently dropped.
    pages = pdf_service.get_pages_for_chapters(tmp_path / "x.pdf", [0, 99])
    assert pages == [0, 1]


# ---------- extract_pages ----------


def _make_multi_page_pdf(path, pages: int = 3):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    with path.open("wb") as f:
        writer.write(f)
    return path


def test_extract_pages_writes_subset_to_output_path(tmp_path):
    src = _make_multi_page_pdf(tmp_path / "src.pdf", pages=3)
    out = tmp_path / "out.pdf"

    result_path = pdf_service.extract_pages(src, [0, 2], output_path=out)
    assert result_path == str(out)
    assert out.exists()

    extracted = PdfReader(str(out))
    assert len(extracted.pages) == 2


def test_extract_pages_returns_bytes_when_no_output_path(tmp_path):
    src = _make_multi_page_pdf(tmp_path / "src.pdf", pages=2)
    pdf_bytes = pdf_service.extract_pages(src, [0])
    assert isinstance(pdf_bytes, bytes)
    # Verify the returned bytes are a valid PDF.
    reader = PdfReader(io.BytesIO(pdf_bytes))
    assert len(reader.pages) == 1


def test_extract_pages_silently_drops_out_of_range_indices(tmp_path):
    src = _make_multi_page_pdf(tmp_path / "src.pdf", pages=2)
    pdf_bytes = pdf_service.extract_pages(src, [0, 99])
    reader = PdfReader(io.BytesIO(pdf_bytes))
    assert len(reader.pages) == 1  # only page 0 was valid


def test_extract_pages_raises_for_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        pdf_service.extract_pages(tmp_path / "missing.pdf", [0])


# ---------- encode_pdf_to_base64 / encode_pdf_pages_to_base64 ----------


def test_encode_pdf_to_base64_round_trips(tmp_pdf):
    encoded = pdf_service.encode_pdf_to_base64(tmp_pdf)
    decoded = base64.standard_b64decode(encoded)
    # Decoded bytes start with the PDF magic header.
    assert decoded.startswith(b"%PDF")
    # And match the file on disk.
    assert decoded == tmp_pdf.read_bytes()


def test_encode_pdf_to_base64_raises_for_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        pdf_service.encode_pdf_to_base64(tmp_path / "missing.pdf")


def test_encode_pdf_pages_to_base64_returns_subset(tmp_path):
    src = _make_multi_page_pdf(tmp_path / "src.pdf", pages=3)
    encoded = pdf_service.encode_pdf_pages_to_base64(src, [0, 2])
    decoded = base64.standard_b64decode(encoded)
    reader = PdfReader(io.BytesIO(decoded))
    assert len(reader.pages) == 2


# ---------- generate_page_thumbnails ----------


def test_generate_page_thumbnails_raises_for_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        pdf_service.generate_page_thumbnails(tmp_path / "missing.pdf")


def test_generate_page_thumbnails_returns_list_per_page(tmp_pdf, monkeypatch):
    """Bypass pdf2image's poppler dependency — we only want to verify the
    list shape and per-page error fallback, not the rendering itself."""
    # Force `convert_from_path` to raise; service should fall through to
    # the "thumbnail: None" branch rather than crash the whole call.
    monkeypatch.setattr(
        pdf_service,
        "convert_from_path",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("no poppler")),
    )
    thumbnails = pdf_service.generate_page_thumbnails(tmp_pdf)
    assert len(thumbnails) == 1
    assert thumbnails[0]["thumbnail"] is None
    assert thumbnails[0]["page_index"] == 0


def test_generate_page_thumbnails_filters_invalid_indices(tmp_pdf, monkeypatch):
    monkeypatch.setattr(
        pdf_service,
        "convert_from_path",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("skip")),
    )
    # The fixture PDF has 1 page; index 5 is out of range and should be
    # filtered out before any rendering attempt.
    thumbnails = pdf_service.generate_page_thumbnails(tmp_pdf, page_indices=[0, 5])
    assert len(thumbnails) == 1
    assert thumbnails[0]["page_index"] == 0
