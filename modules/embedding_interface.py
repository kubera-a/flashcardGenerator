"""
Embedding Interface Module
--------------------------
Thin client for the OpenAI embeddings endpoint. Mirrors `LLMInterface`'s
init shape and bounded-retry pattern so the two interfaces are
recognisable side-by-side.

Why a separate class (not a method on `LLMInterface`):

- The embedding API is a different OpenAI surface (`client.embeddings`
  vs `client.chat.completions`) with different request/response shapes.
- Embedding model lifecycle is independent from chat-model lifecycle
  (see `RAG-DECISIONS.md` §4 — "parallel to LLM_CONFIG; do NOT extend").
- A v1.5 swap to Voyage (per the same survey, §Axis D) is a clean
  EmbeddingInterface-only change; `LLMInterface` is untouched.

Retry policy is identical to `_RETRY_LLM` in `modules/llm_interface.py`:
typed SDK exceptions, bounded attempts, exponential jitter wait,
~30s max wall time on full failure.
"""

from __future__ import annotations

import logging

import httpx
import openai
from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from config.settings import (
    EMBEDDING_CONFIG,
    EMBEDDING_CONNECT_TIMEOUT_SECONDS,
    EMBEDDING_REQUEST_TIMEOUT_SECONDS,
    OPENAI_API_KEY,
)

logger = logging.getLogger(__name__)


# Same retry pattern as LLMInterface — typed SDK exceptions, bounded.
# Embeddings don't share Anthropic's SDK (v1 is OpenAI-only), so this
# only lists openai exception types. When Voyage lands in v1.5, add
# its rate-limit/connect/internal-error types here.
_RETRY_EMBED = retry(
    retry=retry_if_exception_type(
        (
            openai.RateLimitError,
            openai.APIConnectionError,
            openai.InternalServerError,
        )
    ),
    wait=wait_exponential_jitter(initial=1, max=60),
    stop=stop_after_attempt(5),
    before_sleep=before_sleep_log(logger, logging.WARNING),
    reraise=True,
)


_EMBED_TIMEOUT = httpx.Timeout(
    EMBEDDING_REQUEST_TIMEOUT_SECONDS, connect=EMBEDDING_CONNECT_TIMEOUT_SECONDS
)


class EmbeddingInterface:
    """Thin client for the OpenAI embeddings endpoint.

    Single method (`embed`) takes a batch of texts and returns the
    embedding vectors. Batching is the caller's responsibility — but
    OpenAI's API accepts up to 2048 inputs per call, which collapses
    a 100-chunk paper into one HTTP round-trip (see R1 ingestion
    discussion in `ROADMAP-RAG.md`).

    Args:
        provider: Embedding provider. Only ``"openai"`` is supported in
            v1; ``"voyage"`` lands in v1.5 (per
            `RAG-DECISIONS.md` §2.2).
    """

    def __init__(self, provider: str = "openai"):
        self.provider = provider.lower()
        self.config = EMBEDDING_CONFIG.get(self.provider)
        if self.config is None:
            raise ValueError(f"Unsupported embedding provider: {provider}")

        if self.provider == "openai":
            if not OPENAI_API_KEY:
                raise ValueError("OpenAI API key is required but not provided")
            self.client = openai.OpenAI(api_key=OPENAI_API_KEY, timeout=_EMBED_TIMEOUT)
        else:
            # Defensive — config.get above already filters.
            raise ValueError(f"Unsupported embedding provider: {provider}")

        logger.info(
            "Initialized EmbeddingInterface: provider=%s model=%s dimensions=%d",
            self.provider,
            self.config["default_model"],
            self.config["dimensions"],
        )

    @_RETRY_EMBED
    def embed(self, texts: list[str]) -> list[list[float]]:
        """Embed a batch of texts.

        Args:
            texts: A list of strings to embed. Empty list returns an
                empty list (no API call). The OpenAI batch endpoint
                accepts up to 2048 inputs per call.

        Returns:
            A list of float lists. ``len(result) == len(texts)`` and
            each inner list has ``self.config["dimensions"]`` entries.

        Raises:
            openai.APIError subclasses: pre-retry-exhaustion errors
                propagate (auth, bad-request, etc.). Transient errors
                (rate-limit, connect, 5xx) are retried by
                ``_RETRY_EMBED``.
        """
        if not texts:
            return []

        response = self.client.embeddings.create(
            model=self.config["default_model"],
            input=texts,
            dimensions=self.config["dimensions"],
        )
        # The SDK returns data sorted by `index` for batch requests; we
        # extract `embedding` in the same order. Trust the SDK's
        # contract here — the v1 lockfile pins openai>=1.66 which has
        # this stable.
        return [item.embedding for item in response.data]
