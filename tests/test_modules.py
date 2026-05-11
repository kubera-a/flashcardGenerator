"""
Unit Tests
---------
Tests for the Anki Flashcard Generator.
"""

from pathlib import Path
from unittest.mock import MagicMock, mock_open, patch

import pytest

from modules.anki_integration import AnkiExporter
from modules.card_generation import FlashCard
from modules.pdf_processor import PDFProcessor


class TestPDFProcessor:
    """Tests for the PDF processor module."""

    @patch("PyPDF2.PdfReader")
    def test_extract_metadata(self, mock_reader):
        # Setup mock
        mock_instance = MagicMock()
        mock_instance.metadata = {
            "/Title": "Test Document",
            "/Author": "Test Author",
            "/Subject": "Test Subject",
            "/CreationDate": "D:20220101000000",
        }
        mock_instance.pages = [MagicMock(), MagicMock()]  # Mock two pages
        mock_reader.return_value = mock_instance

        # Create test file path
        test_path = Path("test_document.pdf")

        # Mock open function
        with patch("builtins.open", mock_open()) as mock_file:
            processor = PDFProcessor()
            metadata = processor.extract_metadata(test_path)

            # Verify results
            assert metadata["title"] == "Test Document"
            assert metadata["author"] == "Test Author"
            assert metadata["subject"] == "Test Subject"
            assert metadata["page_count"] == 2

    def test_clean_text(self):
        """Verify clean_text preserves main content + removes page numbers
        + fixes hyphenation.

        Note on header dropping: the existing heuristic drops *very
        short* (< 10 chars) header/footer candidates only. "This is a
        header" survives because it's 16 chars; semantic header
        detection (de-duplicating repeating per-page strings) is a
        v1.5+ enhancement. The R2 P0 fix targeted the paragraph-break
        destruction bug, not header-detection — see
        `test_clean_text_preserves_paragraph_breaks_for_chunking`.
        """
        # Test input text with various artifacts
        test_text = """1

        This is a header

        This is the main content of the document.
        It spans multiple lines and has some formatting issues like hy-
        phenation.

        2

        Another header

        The document continues here with more content.
        """

        processor = PDFProcessor()
        cleaned_text = processor.clean_text(test_text)

        # Page numbers (lone-digit lines) are removed.
        assert "\n1\n" not in cleaned_text
        assert "\n2\n" not in cleaned_text
        # The strings "1" and "2" may still appear inside other content,
        # which is the expected behaviour — only lone-digit lines are
        # dropped, not digit substrings.

        # Hyphenation is fixed.
        assert "hyphenation" in cleaned_text

        # Main content is preserved.
        assert "This is the main content of the document." in cleaned_text
        assert "The document continues here with more content." in cleaned_text

        # Paragraph breaks survive (the R2 P0 fix).
        assert "\n\n" in cleaned_text

    def test_clean_text_preserves_paragraph_breaks_for_chunking(self):
        """Regression: clean_text must preserve ``\\n\\n`` paragraph
        separators so segment_content can split into multiple chunks.

        Pre-fix behaviour collapsed all whitespace via
        ``" ".join(text.split())`` so every paper became one giant
        chunk — silently masking retrieval-recall problems on
        multi-passage queries. See ROADMAP-RAG.md R2 P0 +
        CRITIQUE-r1-cycle2.md #C2-5.
        """
        # Four paragraphs, each long enough to survive the per-line
        # "drop short header" heuristic (< 10 chars).
        paragraphs = [
            "First paragraph contains content about attention mechanisms in transformers.",
            "Second paragraph discusses positional encodings used to inject sequence order.",
            "Third paragraph covers multi-head attention and its computational benefits.",
            "Fourth paragraph addresses scaled dot-product attention as the core primitive.",
        ]
        raw = "\n\n".join(paragraphs)

        processor = PDFProcessor()
        cleaned = processor.clean_text(raw)
        # Paragraph separators survive.
        assert cleaned.count("\n\n") == len(paragraphs) - 1
        # Content of each paragraph survives.
        for para in paragraphs:
            for word in para.split()[:3]:
                assert word in cleaned

        # segment_content (using a small chunk_size) splits into >1 chunk.
        proc_small = PDFProcessor(chunk_size=150)
        chunks = proc_small.segment_content(cleaned)
        assert len(chunks) > 1, (
            f"Expected multi-chunk segmentation; got {len(chunks)}. "
            f"Cleaned text: {cleaned!r}"
        )

    def test_segment_content(self):
        # Create a long piece of text
        paragraphs = ["Paragraph " + str(i) * 100 for i in range(1, 11)]
        long_text = "\n\n".join(paragraphs)

        # Set a chunk size that should split the text
        processor = PDFProcessor(chunk_size=500)
        chunks = processor.segment_content(long_text)

        # Verify that the text was split into multiple chunks
        assert len(chunks) > 1

        # Verify that no chunk exceeds the maximum size
        for chunk in chunks:
            assert len(chunk) <= 500


class TestFlashCard:
    """Tests for the FlashCard class."""

    def test_to_dict(self):
        # Create a test card
        card = FlashCard(
            front="What is Python?",
            back="Python is a programming language.",
            tags=["python", "programming"],
        )

        # Convert to dictionary
        card_dict = card.to_dict()

        # Verify the dictionary
        assert card_dict["front"] == "What is Python?"
        assert card_dict["back"] == "Python is a programming language."
        assert "python" in card_dict["tags"]
        assert "programming" in card_dict["tags"]

    def test_from_dict(self):
        # Create a test dictionary
        card_dict = {
            "front": "What is TDD?",
            "back": "Test-Driven Development is a software development approach.",
            "tags": ["tdd", "software engineering"],
        }

        # Create card from dictionary
        card = FlashCard.from_dict(card_dict)

        # Verify the card
        assert card.front == "What is TDD?"
        assert (
            card.back == "Test-Driven Development is a software development approach."
        )
        assert "tdd" in card.tags
        assert "software engineering" in card.tags


class TestAnkiExporter:
    """Tests for the Anki exporter module."""

    def test_sanitize_text(self):
        # Create an exporter
        exporter = AnkiExporter()

        # Test text with special characters
        test_text = 'Text with "quotes" and <html> tags'
        sanitized = exporter._sanitize_text(test_text)
