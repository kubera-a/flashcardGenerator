"""Contract tests for `backend/services/rag_prompts.py`.

These tests pin the load-bearing wording of `RAG_SYSTEM_PROMPT` and the
shape of `RAG_OUTPUT_FORMAT`. They're deliberately brittle — a future
"prompt cleanup" PR that strips the citation-identifier anti-instruction
should trip these tests and force the author to make the change
explicit. See CRITIQUE-r2-cycle2.md #7.
"""

from __future__ import annotations

import pytest

from backend.db.schemas import RAGChunkWithScore
from backend.services.rag_prompts import (
    RAG_OUTPUT_FORMAT,
    RAG_SYSTEM_PROMPT,
    build_rag_prompt,
)


class TestRAGSystemPrompt:
    """The system prompt is the only defense against citation-by-index
    hallucination (CRITIQUE-r2.md #2). Snapshot the load-bearing rules.
    """

    def test_prompt_forbids_bracketed_index_as_citation(self):
        """The anti-instruction must appear verbatim — without it the
        LLM may emit `chunk_id: 1` when it means passage `[1]`.
        """
        assert "NEVER cite by the bracketed" in RAG_SYSTEM_PROMPT

    def test_prompt_requires_chunk_id_from_parentheses(self):
        """The positive instruction must call out the parenthesised
        chunk_id as the source-of-truth identifier.
        """
        assert "chunk_id" in RAG_SYSTEM_PROMPT
        assert "parentheses" in RAG_SYSTEM_PROMPT

    def test_prompt_acknowledges_bracketed_index_in_prose(self):
        """CRITIQUE-r2-cycle2.md #6 — the bracketed index has a role
        (prose reference). The prompt must explain that role so the
        model doesn't read the anti-instruction as "never reference
        passages at all."
        """
        # The prose-role acknowledgement should be present without
        # over-pinning the exact phrasing.
        assert "prose" in RAG_SYSTEM_PROMPT.lower()
        assert "may refer" in RAG_SYSTEM_PROMPT.lower()

    def test_prompt_requires_grounded_refusal(self):
        """If the passages don't contain the answer, the model must say
        so rather than guess — load-bearing for the no-retrieval path
        (`test_rag_query_with_empty_corpus_returns_200`).
        """
        assert "do not contain the answer" in RAG_SYSTEM_PROMPT


class TestRAGOutputFormat:
    """The output_format dict is the LLM-facing schema for citations.
    Drift here breaks `RAGAnswer` deserialization and the
    citation-validator.
    """

    def test_output_format_required_top_level_keys(self):
        assert RAG_OUTPUT_FORMAT["required"] == ["answer", "citations"]

    def test_citation_item_required_fields(self):
        item = RAG_OUTPUT_FORMAT["properties"]["citations"]["items"]
        assert set(item["required"]) == {"chunk_id", "paper_id", "quote"}

    def test_citation_item_chunk_id_is_integer(self):
        item = RAG_OUTPUT_FORMAT["properties"]["citations"]["items"]
        assert item["properties"]["chunk_id"]["type"] == "integer"

    def test_citation_page_is_nullable_integer(self):
        """R1 chunks don't carry page boundaries; page must accept null."""
        item = RAG_OUTPUT_FORMAT["properties"]["citations"]["items"]
        # Either {"type": ["integer", "null"]} or anyOf — accept the
        # current shape and document the contract.
        page = item["properties"]["page"]
        assert "null" in page.get("type", [])


class TestBuildRAGPrompt:
    """`build_rag_prompt` is a deterministic pure function — pin its
    output shape so refactors don't silently change what reaches the LLM.
    """

    def test_empty_retrieval_uses_no_passages_marker(self):
        user, system, fmt = build_rag_prompt("anything", [], paper_id=None)
        assert "(no passages found)" in user
        assert system == RAG_SYSTEM_PROMPT
        assert fmt is RAG_OUTPUT_FORMAT

    def test_passage_carries_chunk_id_in_parentheses(self):
        """Every passage line must include `chunk_id=N` so the model
        has the identifier the citation rule says to use.
        """
        retrieved = [
            RAGChunkWithScore(
                chunk_id=42,
                paper_id=7,
                chunk_index=0,
                text="example text",
                page_start=4,
                page_end=4,
                score=0.5,
            ),
        ]
        user, _, _ = build_rag_prompt("Q", retrieved, paper_id=7)
        assert "chunk_id=42" in user
        assert "paper_id=7" in user
        assert "page=4" in user

    def test_passage_page_renders_question_mark_when_unknown(self):
        retrieved = [
            RAGChunkWithScore(
                chunk_id=1,
                paper_id=1,
                chunk_index=0,
                text="x",
                page_start=None,
                page_end=None,
                score=0.0,
            ),
        ]
        user, _, _ = build_rag_prompt("Q", retrieved, paper_id=1)
        assert "page=?" in user
