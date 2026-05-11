"""
Configuration Module
------------------
Configuration settings for the Anki Flashcard Generator.

Note: Prompt templates are defined in config/prompts.py
"""

import os
from pathlib import Path

# Load environment variables
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass  # dotenv not installed, using os.environ directly

# Base directories - can be overridden via environment variables
ROOT_DIR = Path(__file__).parent.parent
DATA_DIR = Path(os.getenv("FLASHCARD_DATA_DIR", ROOT_DIR / "data"))

# User-facing directories (intuitive names)
# - INPUT_DIR: Place documents here (PDFs, markdown ZIPs)
# - EXPORTS_DIR: Exported Anki files appear here
INPUT_DIR = Path(os.getenv("FLASHCARD_INPUT_DIR", DATA_DIR / "input"))
EXPORTS_DIR = Path(os.getenv("FLASHCARD_EXPORTS_DIR", DATA_DIR / "exports"))

# Internal processing directories (hidden from user)
PROCESSING_DIR = DATA_DIR / ".processing"
UPLOADS_DIR = PROCESSING_DIR / "uploads"  # Temp storage for uploaded files
EXTRACTIONS_DIR = PROCESSING_DIR / "extractions"  # Extracted markdown/PDF content
CARD_IMAGES_DIR = PROCESSING_DIR / "images"  # Stored card images

# Legacy alias for backwards compatibility
OUTPUT_DIR = EXPORTS_DIR

# Create directories if they don't exist
for directory in [
    DATA_DIR,
    INPUT_DIR,
    EXPORTS_DIR,
    PROCESSING_DIR,
    UPLOADS_DIR,
    EXTRACTIONS_DIR,
    CARD_IMAGES_DIR,
]:
    directory.mkdir(parents=True, exist_ok=True)

# API Configuration
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
DEFAULT_LLM_PROVIDER = os.getenv("DEFAULT_LLM_PROVIDER", "openai")

# LLM parameters
#
# This is the single source of truth for default model names per provider.
# `LLMInterface.__init__` does `self.config = LLM_CONFIG.get(self.provider, {})`
# and then spreads `{**self.config, **kwargs}` into `params`, so the model
# named here flows into every API call unless the caller passes `model=...`
# explicitly. There must be no `params.get("model", "<some-literal>")`
# fallbacks in `modules/llm_interface.py` — the only place a model name
# may appear as a literal is here.
#
# `temperature` and `max_tokens` follow the same rule: declared once here.
#
# Both model names are env-overridable so a deployment can pin a specific
# model version without code changes.
LLM_CONFIG = {
    "openai": {
        "model": os.getenv("OPENAI_MODEL", "gpt-4"),
        "temperature": 0,
        "max_tokens": 1000,
    },
    "anthropic": {
        "model": os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5"),
        "temperature": 0,
        "max_tokens": 32768,
    },
}

# Backend / HTTP configuration
#
# CORS_ALLOWED_ORIGINS is consumed by `backend/main.py` for the FastAPI
# `CORSMiddleware`. The default covers local Vite (5173) and Docker
# frontend (3000) on both `localhost` and `127.0.0.1`. Override in
# staging/production by setting `CORS_ALLOWED_ORIGINS` to a
# comma-separated list of origins. Whitespace around each entry is
# stripped; empty entries are skipped (so trailing commas are tolerated).
_DEFAULT_CORS_ORIGINS = (
    "http://localhost:5173,"
    "http://127.0.0.1:5173,"
    "http://localhost:3000,"
    "http://127.0.0.1:3000"
)
CORS_ALLOWED_ORIGINS: list[str] = [
    origin.strip()
    for origin in os.getenv("CORS_ALLOWED_ORIGINS", _DEFAULT_CORS_ORIGINS).split(",")
    if origin.strip()
]

# LLM HTTP timeouts (seconds), passed to `httpx.Timeout(...)` in
# `modules/llm_interface.py`. The request timeout (10 minutes) bounds the
# end-to-end LLM round trip — large PDFs with reasoning models can take
# minutes to return. The connect timeout (5 seconds) bounds only the TCP
# handshake, so a dead network surfaces fast instead of hanging for the
# full request budget.
LLM_REQUEST_TIMEOUT_SECONDS: float = float(
    os.getenv("LLM_REQUEST_TIMEOUT_SECONDS", "600.0")
)
LLM_CONNECT_TIMEOUT_SECONDS: float = float(
    os.getenv("LLM_CONNECT_TIMEOUT_SECONDS", "5.0")
)

# Embedding configuration — parallel to LLM_CONFIG (NOT an extension).
#
# Embedding models live on a different upgrade cadence than chat models
# and have different params (`dimensions` is meaningless for chat).
# Folding them into LLM_CONFIG would couple two unrelated lifecycles
# and complicate the Voyage swap planned for v1.5 (see
# RAG-DECISIONS.md §2.2 and §4).
#
# Default: `openai.text-embedding-3-small` at full 1536 dims. Do NOT
# truncate to 512 — the prior `SURVEY.md` 512-truncation was for the
# card-dedupe case, not RAG-query. Gap to `-large` is 3.7% on MTEB
# retrieval, below the user's 15% threshold (SURVEY-rag-embedding-index
# §Axis A).
#
# Both model name and dimension are env-overridable so a deployment can
# pin a specific embedding model without code changes — mirrors the
# OPENAI_MODEL / ANTHROPIC_MODEL pattern for LLM_CONFIG.
EMBEDDING_CONFIG = {
    "openai": {
        "default_model": os.getenv("OPENAI_EMBEDDING_MODEL", "text-embedding-3-small"),
        "dimensions": int(os.getenv("OPENAI_EMBEDDING_DIMENSIONS", "1536")),
    },
    # Voyage stanza stubbed for v1.5 when Zotero brings non-English papers.
    # Cross-lingual MIRACL benchmark gap: ~+15% for Voyage-3.5 over
    # text-embedding-3-small (SURVEY-rag-embedding-index §Axis D).
    # "voyage": {
    #     "default_model": "voyage-3.5",
    #     "dimensions": 1024,
    # },
}

# Embedding HTTP timeouts (seconds), mirroring the LLM_* pattern.
# Embedding requests are much smaller than chat completions (no max_tokens
# generation), so a 60s request timeout is generous — most batches finish
# in under a second. Connect timeout matches the LLM side so a dead
# network surfaces fast.
EMBEDDING_REQUEST_TIMEOUT_SECONDS: float = float(
    os.getenv("EMBEDDING_REQUEST_TIMEOUT_SECONDS", "60.0")
)
EMBEDDING_CONNECT_TIMEOUT_SECONDS: float = float(
    os.getenv("EMBEDDING_CONNECT_TIMEOUT_SECONDS", "5.0")
)

# Bit-quantization escape hatch for 50K–250K corpora (off by default).
#
# R0 surfaces the flag so R4 doesn't have to add config — the actual
# `vec0_bit` companion table + 3× rescore path ships in R4. The trigger
# to flip the flag is a measured p95 query latency > 30ms or corpus
# growth past 50K chunks per user. Recall@10 preservation expected at
# 98.47% per Qdrant's benchmark; calibrated on our corpus via
# scripts/bench_bit_quantization.py.
USE_BIT_QUANTIZATION: bool = (
    os.getenv("USE_BIT_QUANTIZATION", "false").lower() == "true"
)

# Anki configuration
ANKI_CONFIG = {
    "default_deck": "Generated::Software_Engineering",
    "default_tags": ["auto_generated", "software_engineering"],
    "card_format": "basic",  # basic, cloze, etc.
}

# AnkiConnect configuration
# In Docker, use host.docker.internal to reach the host machine where Anki runs
ANKI_CONNECT_URL = os.getenv("ANKI_CONNECT_URL", "http://host.docker.internal:8765")

# Processing options (for text extraction fallback)
CHUNK_SIZE = 12000  # characters (~12,000 tokens)

# Logging configuration


def sanitize_filename(name: str) -> str:
    """Sanitize a string for use in filenames and Anki media references."""
    import re

    return re.sub(r"[^\w\-.]", "_", name.replace(" ", "_").lower())


LOGGING_CONFIG = {
    "version": 1,
    "formatters": {
        "standard": {"format": "%(asctime)s - %(name)s - %(levelname)s - %(message)s"},
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "level": "INFO",
            "formatter": "standard",
            "stream": "ext://sys.stdout",
        },
        "file": {
            "class": "logging.FileHandler",
            "level": "DEBUG",
            "formatter": "standard",
            "filename": str(ROOT_DIR / "logs" / "app.log"),
            "mode": "a",
        },
    },
    "loggers": {
        "": {  # root logger
            "handlers": ["console", "file"],
            "level": "DEBUG",
            "propagate": True,
        }
    },
}
