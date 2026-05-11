"""
LLM Interface Module
-------------------
Provides a unified interface for communicating with different LLM providers.
"""

import base64
import json
import logging
import re
from collections.abc import AsyncIterator
from functools import cached_property
from pathlib import Path

import anthropic
import httpx
import openai
from anthropic import Anthropic, AsyncAnthropic
from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from config.settings import (
    ANTHROPIC_API_KEY,
    DEFAULT_LLM_PROVIDER,
    LLM_CONFIG,
    LLM_CONNECT_TIMEOUT_SECONDS,
    LLM_REQUEST_TIMEOUT_SECONDS,
    OPENAI_API_KEY,
)
from modules.pdf_processor import PDFProcessor

logger = logging.getLogger(__name__)


# Shared retry policy for all LLM provider calls.
#
# Replaces the previous pattern of `except Exception` + `if "rate limit" in
# str(e).lower()` + recursive self-call (see learning-docs/03-llm-interface-
# duplication-bug.md for why that pattern was a P1 reliability bug, not just
# code smell).
#
# Catches typed SDK exceptions — the SDKs' public, stable contract — rather
# than substring-matching English error messages that drift between SDK
# versions. Bounds attempts and total wall time so a sustained 429 incident
# can no longer wedge a worker thread for 80+ minutes.
#
# Wait sequence (with jitter): ~1s, ~2s, ~4s, ~8s, then raise. Total max
# wall time on full failure: ~30s. Compare to the previous code's
# unbounded recursion.
_RETRY_LLM = retry(
    retry=retry_if_exception_type(
        (
            anthropic.RateLimitError,
            anthropic.APIConnectionError,
            anthropic.InternalServerError,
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


# Shared httpx timeout configuration for all Anthropic SDK calls.
#
# Both timeouts come from `config/settings.py`. The request timeout
# bounds the full LLM round-trip; the connect timeout bounds only the
# TCP handshake so a dead network surfaces fast. Defining this once at
# module scope avoids three near-identical `httpx.Timeout(...)`
# constructions per call site and keeps the call-site `messages.create`
# blocks visually scannable.
_LLM_TIMEOUT = httpx.Timeout(
    LLM_REQUEST_TIMEOUT_SECONDS, connect=LLM_CONNECT_TIMEOUT_SECONDS
)


# Matches a fenced JSON code block: ```json ... ``` or ``` ... ```
# DOTALL lets `.` cross newlines; non-greedy `.*?` matches the smallest
# block. Used by `_extract_json_from_response` after the bare-load attempt.
_FENCE_RE = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.DOTALL)


def _extract_json_from_response(response: str) -> dict:
    """
    Parse a dict from an LLM response that may be wrapped in markdown fences.

    Replaces three near-identical blocks that previously lived inline in
    ``generate_structured_output``, ``generate_structured_from_pdf``, and
    ``generate_structured_from_markdown``. Those blocks did:

        if response.startswith("```json"):
            response = response.split("```json")[1]
        if response.endswith("```"):
            response = response.rsplit("```", 1)[0]

    which silently truncates output if the response contains more than one
    literal ``` ``` ``json`` marker — a real failure mode for prompt-evolution
    flows where the LLM is asked to suggest improved prompts containing
    fenced examples. See learning-docs/03-llm-interface-duplication-bug.md
    for the full bug-walkthrough.

    Strategy (try in order, first success wins):

      1. **Bare load** — if the response is already valid JSON, just parse it.
         Cheap, common when the model obeys the "no surrounding text" prompt.
      2. **Fence match** — if the response wraps the JSON in markdown fences,
         extract the first fenced block. Uses a non-greedy regex so multiple
         fences don't merge.
      3. **Outermost-brace fallback** — if neither of the above worked, find
         the first ``{`` and the last ``}`` and try parsing what's between.
         Catches the case where the model emits prose before the JSON.

    Raises ``json.JSONDecodeError`` if no JSON can be extracted, with the
    original response as the source string for a useful traceback.

    Args:
        response: The raw string returned by the LLM.

    Returns:
        The parsed dict.

    Raises:
        json.JSONDecodeError: If the response contains no parseable JSON.
    """
    response = response.strip()

    # 1. Try the simple case first — cheap, common.
    try:
        return json.loads(response)
    except json.JSONDecodeError:
        pass

    # 2. Strip markdown fences. Non-greedy match handles multiple ``` blocks
    #    by taking only the first one — fixing the previous code's silent
    #    truncation bug on multi-fence input.
    fence_match = _FENCE_RE.search(response)
    if fence_match:
        try:
            return json.loads(fence_match.group(1))
        except json.JSONDecodeError:
            pass  # fall through to outermost-brace search

    # 3. Outermost-brace fallback — handles "Here's the JSON: { ... }".
    start = response.find("{")
    end = response.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(response[start : end + 1])
        except json.JSONDecodeError:
            pass  # fall through to the final raise

    raise json.JSONDecodeError("No JSON found in response", response, 0)


class LLMInterface:
    """Interface for communicating with Large Language Models."""

    def __init__(self, provider: str = DEFAULT_LLM_PROVIDER):
        """
        Initialize the LLM interface.

        Args:
            provider: The LLM provider to use ('openai' or 'anthropic')
        """
        self.provider = provider.lower()
        self.config = LLM_CONFIG.get(self.provider, {})

        # Initialize the appropriate client
        if self.provider == "openai":
            if not OPENAI_API_KEY:
                raise ValueError("OpenAI API key is required but not provided")
            self.client = openai.OpenAI(api_key=OPENAI_API_KEY)
        elif self.provider == "anthropic":
            if not ANTHROPIC_API_KEY:
                raise ValueError("Anthropic API key is required but not provided")
            self.client = Anthropic(api_key=ANTHROPIC_API_KEY)
        else:
            raise ValueError(f"Unsupported LLM provider: {provider}")

        logger.info(f"Initialized LLM interface with provider: {self.provider}")

    @_RETRY_LLM
    def _call_openai(self, prompt: str, system_prompt: str, **kwargs) -> str:
        """
        Call the OpenAI API with the given prompts.

        Retries on transient failures (rate limits, connection errors, 5xxs)
        via the module-level ``_RETRY_LLM`` decorator. Permanent errors
        (auth, bad-request, etc.) propagate immediately.

        Args:
            prompt: The user prompt
            system_prompt: The system prompt
            **kwargs: Additional parameters to pass to the API

        Returns:
            The LLM response as a string
        """
        params = {**self.config, **kwargs}
        response = self.client.chat.completions.create(
            model=params["model"],
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
            temperature=params["temperature"],
            max_tokens=params["max_tokens"],
        )
        return response.choices[0].message.content

    @cached_property
    def _async_anthropic(self) -> AsyncAnthropic:
        """Lazy-init an `AsyncAnthropic` client for streaming.

        `cached_property` stores the value on the instance dict under
        the *exact* attribute name `_async_anthropic` on first access;
        subsequent accesses skip the descriptor and read the cached
        value directly. This replaces the previous manual
        ``getattr(self, "__async_anthropic", ...)`` dance, which
        triggered Python name mangling to ``_LLMInterface__async_anthropic``
        — subtle and surprising for subclasses and reflection.

        Client-level ``timeout`` is set here in addition to the per-call
        ``timeout=`` kwarg in ``_open_anthropic_stream``. Both layers are
        useful: per-call wins when both are present (and is the right
        place for the bound), but the client-level default catches
        future call-sites that forget to pass the kwarg.

        See CRITIQUE-r0.md findings #3 (timeout) and #5 (cached_property).
        """
        return AsyncAnthropic(api_key=ANTHROPIC_API_KEY, timeout=_LLM_TIMEOUT)

    @cached_property
    def _async_openai(self) -> openai.AsyncOpenAI:
        """Lazy-init an `AsyncOpenAI` client for streaming.

        Same `cached_property` pattern as `_async_anthropic`. Client-level
        ``timeout`` is essential here because the OpenAI streaming open
        was previously without any timeout boundary — a stalled connection
        could hang a FastAPI worker indefinitely (R3 SSE-route territory).

        See CRITIQUE-r0.md findings #3 (timeout) and #5 (cached_property).
        """
        return openai.AsyncOpenAI(api_key=OPENAI_API_KEY, timeout=_LLM_TIMEOUT)

    @_RETRY_LLM
    def _call_anthropic(self, prompt: str, system_prompt: str, **kwargs) -> str:
        """
        Call the Anthropic API with the given prompts.

        Retries on transient failures (rate limits, connection errors, 5xxs)
        via the module-level ``_RETRY_LLM`` decorator. Permanent errors
        (auth, bad-request, etc.) propagate immediately.

        Args:
            prompt: The user prompt
            system_prompt: The system prompt
            **kwargs: Additional parameters to pass to the API

        Returns:
            The LLM response as a string
        """
        params = {**self.config, **kwargs}
        response = self.client.messages.create(
            model=params["model"],
            system=system_prompt,
            messages=[{"role": "user", "content": prompt}],
            temperature=params["temperature"],
            max_tokens=params["max_tokens"],
            timeout=_LLM_TIMEOUT,
        )
        return response.content[0].text

    def generate_completion(
        self, prompt: str, system_prompt: str = "You are a helpful assistant.", **kwargs
    ) -> str:
        """
        Generate a completion using the configured LLM provider.

        Args:
            prompt: The prompt to send to the LLM
            system_prompt: The system prompt for context
            **kwargs: Additional parameters to pass to the provider

        Returns:
            The LLM response as a string
        """
        logger.debug(f"Generating completion with provider: {self.provider}")

        if self.provider == "openai":
            return self._call_openai(prompt, system_prompt, **kwargs)
        elif self.provider == "anthropic":
            return self._call_anthropic(prompt, system_prompt, **kwargs)
        else:
            raise ValueError(f"Unsupported LLM provider: {self.provider}")

    async def stream_generate_completion(
        self,
        prompt: str,
        system_prompt: str = "You are a helpful assistant.",
        **kwargs,
    ) -> AsyncIterator[str]:
        """Stream a completion as an async iterator of text chunks.

        **Retry contract (load-bearing — see learning-docs/05 +
        SURVEY-rag-streaming §Axis B):**

        - **Pre-stream errors** (rate limit / connect error / 5xx on
          request initiation) are retried via the module-level
          ``_RETRY_LLM`` policy applied to ``_open_*_stream``. The
          retry boundary lives entirely *before* any bytes have been
          yielded. Same wait sequence + cap as non-streaming calls.

        - **Mid-stream errors** (after the first token is yielded) are
          **NOT** retried. They propagate to the caller. The user-facing
          affordance is a Regenerate button (R3 territory) — wrapping
          retry around an already-flushed stream would either double-
          stream to the client or require buffering the whole response,
          defeating the purpose of streaming. ``_RETRY_LLM`` deliberately
          does not wrap this method as a whole.

        - **Anthropic mid-stream classification:** the Anthropic SDK
          returns HTTP 200 with the actual error embedded in the SSE
          body. The SDK surfaces this via ``exc.body['error']['type']``
          when iterating the stream. Callers do not need to handle this
          manually — the SDK raises ``anthropic.APIStatusError`` or
          subclasses; we re-raise as-is so the caller sees the typed
          exception with the body attached.

        Args:
            prompt: The user prompt.
            system_prompt: The system prompt for context.
            **kwargs: Additional parameters merged into ``self.config``
                (e.g. ``model``, ``temperature``, ``max_tokens``).

        Yields:
            Text chunks (token deltas) as they arrive from the provider.

        Raises:
            anthropic.APIError / openai.APIError subclasses: pre-stream
                errors after retry exhaustion, or mid-stream errors
                (not retried).
        """
        logger.debug(f"Streaming completion with provider: {self.provider}")

        if self.provider == "anthropic":
            stream_ctx = await self._open_anthropic_stream(
                prompt, system_prompt, **kwargs
            )
            async with stream_ctx as stream:
                async for text in stream.text_stream:
                    yield text
        elif self.provider == "openai":
            stream = await self._open_openai_stream(
                prompt, system_prompt, **kwargs
            )
            # `openai.AsyncStream` is an async-context-manager. Entering it
            # via `async with` ensures __aexit__ fires on consumer
            # cancellation (R3 SSE-route territory) and the underlying
            # HTTP/2 stream is released deterministically. Without this,
            # cleanup is left to finaliser/GC and can leak connections
            # under load. Symmetric with the Anthropic branch above.
            # See CRITIQUE-r0.md #C3 (Cycle 2).
            async with stream:
                async for chunk in stream:
                    # OpenAI chunk shape: choices[0].delta.content may be
                    # None for non-content events (role, tool_call,
                    # finish_reason).
                    if chunk.choices and chunk.choices[0].delta.content:
                        yield chunk.choices[0].delta.content
        else:
            raise ValueError(f"Unsupported LLM provider: {self.provider}")

    @_RETRY_LLM
    async def _open_anthropic_stream(
        self, prompt: str, system_prompt: str, **kwargs
    ):
        """Pre-stream open for Anthropic — retried by ``_RETRY_LLM``.

        Returns the ``AsyncMessageStreamManager`` *without* entering its
        async-context. The caller does ``async with`` on the manager,
        which performs the actual HTTP request (and that's where the
        retry boundary lives — see ``stream_generate_completion``
        docstring).

        Concretely: ``client.messages.stream(...)`` returns a manager
        synchronously; ``__aenter__`` is where the HTTP POST actually
        fires. Tenacity wraps this coroutine, so any pre-stream error
        (rate-limit, connect, 5xx) classified via
        ``retry_if_exception_type`` retries the whole open. By the time
        the manager yields its first text-delta, we're past the retry
        boundary.
        """
        # Note: tenacity will retry the entire coroutine on transient
        # errors. The manager construction is cheap; the real work is
        # the HTTP request inside __aenter__, which is what the caller
        # awaits.
        params = {**self.config, **kwargs}
        return self._async_anthropic.messages.stream(
            model=params["model"],
            system=system_prompt,
            messages=[{"role": "user", "content": prompt}],
            temperature=params["temperature"],
            max_tokens=params["max_tokens"],
            timeout=_LLM_TIMEOUT,
        )

    @_RETRY_LLM
    async def _open_openai_stream(
        self, prompt: str, system_prompt: str, **kwargs
    ):
        """Pre-stream open for OpenAI — retried by ``_RETRY_LLM``.

        Returns the ``AsyncStream`` directly. Unlike Anthropic, OpenAI's
        async-stream is iterable without an explicit context manager;
        ``async for chunk in stream`` is the supported pattern.

        The actual HTTP request fires here (the ``await``); retry covers
        that. Mid-stream errors during iteration are raised by the SDK
        (typically ``openai.APIError`` subclasses) and propagate to the
        caller without retry.
        """
        params = {**self.config, **kwargs}
        return await self._async_openai.chat.completions.create(
            model=params["model"],
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
            temperature=params["temperature"],
            max_tokens=params["max_tokens"],
            stream=True,
            # Per-call timeout in addition to the client-level default
            # set on `self._async_openai`. Without it, a stalled
            # connection (no bytes from the server) hangs the worker
            # until process restart. See CRITIQUE-r0.md finding #3.
            timeout=_LLM_TIMEOUT,
        )

    def generate_structured_output(
        self,
        prompt: str,
        output_format: dict,
        system_prompt: str = "You are a helpful assistant that outputs structured JSON.",
        **kwargs,
    ) -> dict:
        """
        Generate structured output (JSON) using the LLM.

        Args:
            prompt: The prompt to send to the LLM
            output_format: Dictionary specifying the expected output format
            system_prompt: The system prompt for context
            **kwargs: Additional parameters to pass to the provider

        Returns:
            The parsed structured response as a dictionary
        """
        # Enhance the system prompt with formatting instructions
        format_description = json.dumps(output_format, indent=2)
        enhanced_system_prompt = (
            f"{system_prompt}\n\n"
            f"You must respond with a valid JSON object using the following format:\n"
            f"{format_description}\n\n"
            f"Do not include any text outside of the JSON object."
        )

        # Enhance the user prompt to emphasize JSON output
        enhanced_prompt = (
            f"{prompt}\n\n"
            f"Remember to respond with only a valid JSON object according to the specified format."
        )

        max_retries = 3
        for attempt in range(max_retries):
            try:
                response = self.generate_completion(
                    enhanced_prompt, enhanced_system_prompt, **kwargs
                )
                return _extract_json_from_response(response)

            except json.JSONDecodeError as e:
                logger.warning(
                    f"Failed to parse JSON response (attempt {attempt + 1}/{max_retries}): {e}"
                )

                if attempt == max_retries - 1:
                    logger.error(
                        f"JSON parsing failed after {max_retries} attempts. Last response: {response}"
                    )
                    raise

                # Add more explicit instructions for retry
                enhanced_system_prompt += "\nYOUR PREVIOUS RESPONSE WAS NOT VALID JSON. ENSURE YOU RETURN ONLY VALID JSON WITH NO MARKDOWN OR OTHER TEXT."

    def supports_native_pdf(self) -> bool:
        """
        Check if the current provider supports native PDF processing.

        Returns:
            True if the provider can process PDFs natively, False otherwise
        """
        return self.provider == "anthropic"

    def _encode_pdf_to_base64(self, pdf_path: str | Path) -> str:
        """
        Encode a PDF file to base64.

        Args:
            pdf_path: Path to the PDF file

        Returns:
            Base64-encoded string of the PDF content
        """
        return base64.standard_b64encode(Path(pdf_path).read_bytes()).decode("utf-8")

    @_RETRY_LLM
    def _call_anthropic_with_pdf(
        self,
        pdf_data: str,
        prompt: str,
        system_prompt: str,
        images: list[tuple[str, str]] | None = None,
        **kwargs,
    ) -> str:
        """
        Call the Anthropic API with a PDF document and optional images.

        Retries on transient failures (rate limits, connection errors, 5xxs)
        via the module-level ``_RETRY_LLM`` decorator. Permanent errors
        (auth, bad-request, etc.) propagate immediately.

        Args:
            pdf_data: Base64-encoded PDF data
            prompt: The text prompt
            system_prompt: The system prompt
            images: Optional list of (base64_data, media_type) tuples for
                    extracted images to send alongside the PDF
            **kwargs: Additional parameters
        """
        params = {**self.config, **kwargs}

        # Build content: PDF first, then individual images, then text prompt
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
                content.append(
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": media_type,
                            "data": img_data,
                        },
                    }
                )

        content.append(
            {
                "type": "text",
                "text": prompt,
            }
        )

        response = self.client.messages.create(
            model=params["model"],
            system=system_prompt,
            messages=[{"role": "user", "content": content}],
            temperature=params["temperature"],
            max_tokens=params["max_tokens"],
            timeout=_LLM_TIMEOUT,
        )
        return response.content[0].text

    def generate_from_pdf(
        self,
        pdf_path: str | Path,
        prompt: str,
        system_prompt: str = "You are a helpful assistant.",
        page_indices: list[int] | None = None,
        images: list[tuple[str, str]] | None = None,
        **kwargs,
    ) -> str:
        """
        Generate a completion from a PDF document.

        For providers that support native PDF processing (Anthropic), the PDF
        is sent directly to the API. For other providers, text is extracted
        and sent as a regular prompt.

        Args:
            pdf_path: Path to the PDF file
            prompt: The prompt to send with the PDF
            system_prompt: The system prompt for context
            page_indices: Optional list of 0-based page indices to process.
                         If None, all pages are processed.
            images: Optional list of (base64_data, media_type) tuples for
                    extracted images to send alongside the PDF
            **kwargs: Additional parameters to pass to the provider

        Returns:
            The LLM response as a string
        """
        logger.debug(f"Generating from PDF with provider: {self.provider}")

        if self.supports_native_pdf():
            # Use native PDF support for Anthropic
            pdf_data = self._encode_pdf_to_base64(pdf_path)
            return self._call_anthropic_with_pdf(
                pdf_data, prompt, system_prompt, images=images, **kwargs
            )
        else:
            # Fall back to text extraction for other providers
            processor = PDFProcessor()
            chunks, metadata = processor.process_pdf(str(pdf_path))

            # If page_indices specified, filter chunks (approximate by chunk index)
            if page_indices is not None:
                # This is approximate since chunks don't map 1:1 to pages
                # For better control, the PDF processor would need enhancement
                pass

            # Combine chunks into a single text
            combined_text = "\n\n".join(chunks)

            # Create an enhanced prompt with the extracted text
            enhanced_prompt = f"{prompt}\n\nDocument content:\n{combined_text}"

            return self.generate_completion(enhanced_prompt, system_prompt, **kwargs)

    def generate_structured_from_pdf(
        self,
        pdf_path: str | Path,
        prompt: str,
        output_format: dict,
        system_prompt: str = "You are a helpful assistant that outputs structured JSON.",
        page_indices: list[int] | None = None,
        images: list[tuple[str, str]] | None = None,
        **kwargs,
    ) -> dict:
        """
        Generate structured output (JSON) from a PDF document.

        Args:
            pdf_path: Path to the PDF file
            prompt: The prompt to send with the PDF
            output_format: Dictionary specifying the expected output format
            system_prompt: The system prompt for context
            page_indices: Optional list of 0-based page indices to process
            images: Optional list of (base64_data, media_type) tuples for
                    extracted images to send alongside the PDF
            **kwargs: Additional parameters to pass to the provider

        Returns:
            The parsed structured response as a dictionary
        """
        # Enhance the system prompt with formatting instructions
        format_description = json.dumps(output_format, indent=2)
        enhanced_system_prompt = (
            f"{system_prompt}\n\n"
            f"You must respond with a valid JSON object using the following format:\n"
            f"{format_description}\n\n"
            f"Do not include any text outside of the JSON object."
        )

        # Enhance the user prompt to emphasize JSON output
        enhanced_prompt = (
            f"{prompt}\n\n"
            f"Remember to respond with only a valid JSON object according to the specified format."
        )

        max_retries = 3
        for attempt in range(max_retries):
            try:
                response = self.generate_from_pdf(
                    pdf_path=pdf_path,
                    prompt=enhanced_prompt,
                    system_prompt=enhanced_system_prompt,
                    page_indices=page_indices,
                    images=images,
                    **kwargs,
                )
                return _extract_json_from_response(response)

            except json.JSONDecodeError as e:
                logger.warning(
                    f"Failed to parse JSON from PDF response (attempt {attempt + 1}/{max_retries}): {e}"
                )

                if attempt == max_retries - 1:
                    logger.error(
                        f"JSON parsing failed after {max_retries} attempts. Last response: {response}"
                    )
                    raise

                enhanced_system_prompt += "\nYOUR PREVIOUS RESPONSE WAS NOT VALID JSON. ENSURE YOU RETURN ONLY VALID JSON WITH NO MARKDOWN OR OTHER TEXT."

    def _encode_image_to_base64(self, image_path: Path) -> tuple[str, str]:
        """
        Encode an image file to base64 and determine its media type.

        Args:
            image_path: Path to the image file

        Returns:
            Tuple of (base64_data, media_type)
        """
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

    @_RETRY_LLM
    def _call_anthropic_with_images(
        self,
        text_content: str,
        images: list[tuple[str, str]],  # List of (base64_data, media_type)
        system_prompt: str,
        **kwargs,
    ) -> str:
        """
        Call Anthropic API with text and multiple images.

        Retries on transient failures (rate limits, connection errors, 5xxs)
        via the module-level ``_RETRY_LLM`` decorator. Permanent errors
        (auth, bad-request, etc.) propagate immediately.

        Args:
            text_content: The text prompt
            images: List of (base64_data, media_type) tuples
            system_prompt: The system prompt
            **kwargs: Additional parameters

        Returns:
            The LLM response as a string
        """
        params = {**self.config, **kwargs}

        # Build content array with images first, then text
        content = []
        for img_data, media_type in images:
            content.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": media_type,
                        "data": img_data,
                    },
                }
            )
        content.append(
            {
                "type": "text",
                "text": text_content,
            }
        )

        response = self.client.messages.create(
            model=params["model"],
            system=system_prompt,
            messages=[{"role": "user", "content": content}],
            temperature=params["temperature"],
            max_tokens=params["max_tokens"],
            timeout=_LLM_TIMEOUT,
        )
        return response.content[0].text

    def generate_structured_from_markdown(
        self,
        markdown_content: str,
        images: list[Path],
        prompt: str,
        output_format: dict,
        system_prompt: str = "You are a helpful assistant that outputs structured JSON.",
        **kwargs,
    ) -> dict:
        """
        Generate structured output from markdown content with images.

        This method sends markdown text along with associated images to Claude
        for multimodal understanding and card generation.

        Args:
            markdown_content: The markdown text content
            images: List of image paths to include
            prompt: The user prompt
            output_format: Dictionary specifying expected output format
            system_prompt: The system prompt
            **kwargs: Additional parameters

        Returns:
            Parsed JSON response as a dictionary

        Raises:
            ValueError: If not using Anthropic provider
        """
        if not self.supports_native_pdf():
            raise ValueError("Image support requires Anthropic provider")

        # Encode all images
        encoded_images = []
        for img_path in images:
            if img_path.exists():
                data, media_type = self._encode_image_to_base64(img_path)
                encoded_images.append((data, media_type))
                logger.debug(f"Encoded image: {img_path.name} ({media_type})")

        logger.info(f"Sending {len(encoded_images)} images with markdown to Claude")

        # Combine markdown and prompt
        full_prompt = f"{prompt}\n\n## Document Content:\n{markdown_content}"

        # Add output format instructions
        format_desc = json.dumps(output_format, indent=2)
        enhanced_system = (
            f"{system_prompt}\n\n"
            f"You must respond with a valid JSON object using the following format:\n"
            f"{format_desc}\n\n"
            f"Do not include any text outside of the JSON object."
        )

        max_retries = 3
        for attempt in range(max_retries):
            try:
                response = self._call_anthropic_with_images(
                    full_prompt, encoded_images, enhanced_system, **kwargs
                )
                return _extract_json_from_response(response)

            except json.JSONDecodeError as e:
                logger.warning(
                    f"Failed to parse JSON from markdown response "
                    f"(attempt {attempt + 1}/{max_retries}): {e}"
                )

                if attempt == max_retries - 1:
                    logger.error(
                        f"JSON parsing failed after {max_retries} attempts. "
                        f"Last response: {response}"
                    )
                    raise

                enhanced_system += (
                    "\nYOUR PREVIOUS RESPONSE WAS NOT VALID JSON. "
                    "ENSURE YOU RETURN ONLY VALID JSON WITH NO MARKDOWN OR OTHER TEXT."
                )
