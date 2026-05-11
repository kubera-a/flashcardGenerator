"""Citation-first RAG prompt template.

Builds the (user_prompt, system_prompt, output_format) triple consumed by
``LLMInterface.generate_structured_output`` for the non-streaming RAG
endpoint (`POST /api/v1/rag/query`). Streaming variants (R3) will reuse
the same wording for fairness when comparing latencies; the structure of
the JSON output is shared.

Why a separate module (not inline in ``rag_service``):
  - The prompt is product-surface text. Iterating on its wording
    benefits from a one-file edit boundary that doesn't touch retrieval
    or validation logic.
  - Future A3 (Anthropic native citations) opportunistic optimization
    will swap the prompt-builder, not the orchestrator.

Locked decisions:
  - **A1 emission pattern** — ``{answer, citations: [{chunk_id,
    paper_id, page, quote}, ...]}`` per RAG-DECISIONS.md §2.3.
  - **Chunks are presented tagged with their numeric chunk_id** so
    the LLM has something concrete to cite. We do *not* renumber the
    chunks in the prompt — that would force a server-side re-map of
    each citation, doubling the failure modes. The model emits the
    real chunk_id; validation just intersects with the retrieved set.
  - **Refusal behaviour** — if the passages don't contain the answer,
    the model is instructed to say so. This is the only honest answer
    in a retrieval-augmented setting; we'd rather see "the passages
    don't say" than a hallucinated citation chip.
"""

from __future__ import annotations

from backend.db.schemas import RAGChunkWithScore


# System-prompt template, shared across all (paper_id, query) pairs.
# The single-paper vs cross-library distinction is purely the set of
# retrieved chunks the user prompt embeds — the system prompt is the
# same. Kept module-scope so callers can override it for offline
# evaluation if needed (`build_rag_prompt(..., system_prompt=...)`
# isn't there yet — flagged in production-deltas).
RAG_SYSTEM_PROMPT = (
    "You are a careful explainer. Answer the user's question using ONLY "
    "the provided passages. Every factual claim in your answer must be "
    "grounded in a citation referring to one of the passages by its "
    "chunk_id. If the passages do not contain the answer, say so "
    "explicitly rather than guessing.\n\n"
    "Output a JSON object with two keys:\n"
    "  - `answer`: your prose answer (1-3 short paragraphs, ~200 words "
    "max).\n"
    "  - `citations`: a list of objects, each with `chunk_id` "
    "(integer), `paper_id` (integer), `page` (integer or null), and "
    "`quote` (a short verbatim string from that chunk that supports "
    "the claim — 15-40 words).\n\n"
    "IMPORTANT — citation identifier rules (CRITIQUE-r2.md #2):\n"
    "  - Cite ONLY by the `chunk_id` integer shown in parentheses next "
    "to each passage, e.g. `(chunk_id=42, paper_id=7, page=4)`.\n"
    "  - NEVER cite by the bracketed passage index, e.g. `[1]`, `[2]`. "
    "The bracketed index is a reading aid for your prose ONLY — it is "
    "NOT a valid `chunk_id` value.\n"
    "  - In your prose `answer`, you MAY refer to passages by their "
    "bracketed index (e.g., \"as shown in [2], ...\") — that is what "
    "the bracketed index is for. The JSON `citations` list MUST still "
    "use the chunk_id integer from parentheses.\n"
    "  - Example: if passage `[1] (chunk_id=42, paper_id=7, page=4)` "
    "supports your claim, you can write \"as shown in [1], ...\" in "
    "the prose, and emit `{\"chunk_id\": 42, ...}` in the citations, "
    "never `{\"chunk_id\": 1, ...}`.\n"
    "  - Cite only chunk_ids that appear in the Passages list. Never "
    "invent chunk_ids."
)


# JSON schema for the LLM output. Passed to
# ``LLMInterface.generate_structured_output`` as `output_format`, which
# embeds the shape into the system prompt as a guide. This dict mirrors
# `RAGAnswer` exactly — keeping them aligned is a manual contract for
# v1 (a pydantic-to-jsonschema helper is flagged in production-deltas).
RAG_OUTPUT_FORMAT: dict = {
    "type": "object",
    "properties": {
        "answer": {
            "type": "string",
            "description": "Prose answer grounded in the passages.",
        },
        "citations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "chunk_id": {"type": "integer"},
                    "paper_id": {"type": "integer"},
                    "page": {"type": ["integer", "null"]},
                    "quote": {"type": "string"},
                },
                "required": ["chunk_id", "paper_id", "quote"],
            },
        },
    },
    "required": ["answer", "citations"],
}


def _format_passage(chunk: RAGChunkWithScore, index: int) -> str:
    """Render one retrieved chunk for the user prompt.

    Format choice: ``[N] (chunk_id=K, paper_id=P, page=...) <text>``.
    The leading bracket-N indexer gives the model an anchor for
    referring to the passage in its prose ("as discussed in [2]");
    the parenthesised metadata holds the actual identifier the model
    must cite. Splitting these two concerns made the model
    substantially more reliable in dry-run evaluation than presenting
    one combined number — see comments in CRITIQUE-r2.md (TBD).

    Page is rendered as ``page=N`` if known, ``page=?`` if not — the
    model is instructed to emit ``null`` for unknown pages.
    """
    page_str = (
        f"page={chunk.page_start}" if chunk.page_start is not None else "page=?"
    )
    return (
        f"[{index}] (chunk_id={chunk.chunk_id}, "
        f"paper_id={chunk.paper_id}, {page_str}) {chunk.text}"
    )


def build_rag_prompt(
    query: str,
    retrieved: list[RAGChunkWithScore],
    paper_id: int | None,
) -> tuple[str, str, dict]:
    """Build the (user_prompt, system_prompt, output_format) triple.

    `paper_id` is currently unused in the prompt body — single-paper
    and cross-library queries surface the same scaffolding because the
    distinction is purely "which chunks were retrieved". Kept on the
    signature for symmetry with `rag_service.query(...)` and so a
    future A3 path can branch on it.

    Args:
        query: The user's natural-language question.
        retrieved: Top-k retrieved chunks (already filtered by
            `user_id` and optional `paper_id` at the SQL layer).
        paper_id: Optional single-paper scope marker (informational).

    Returns:
        `(user_prompt, system_prompt, output_format)`. Feed these
        into ``LLMInterface.generate_structured_output(prompt=user,
        system_prompt=system, output_format=output_format)``.
    """
    if not retrieved:
        # The retrieve-no-chunks case still goes through the LLM —
        # asking the model to say "the passages don't contain the
        # answer" is a clean honest path. The empty Passages list
        # makes the refusal the only valid answer.
        passages_block = "(no passages found)"
    else:
        passages_block = "\n\n".join(
            _format_passage(chunk, i + 1) for i, chunk in enumerate(retrieved)
        )

    user_prompt = (
        f"Question: {query}\n\n"
        f"Passages:\n{passages_block}\n\n"
        "Answer with citations."
    )

    return user_prompt, RAG_SYSTEM_PROMPT, RAG_OUTPUT_FORMAT
