"""FastAPI application entry point."""

import logging
import logging.config
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from backend.api.v1.router import api_router
from backend.db.database import SessionLocal, init_db
from backend.db.models import Session as DBSession
from backend.db.models import SessionStatus
from backend.services.prompt_service import seed_initial_prompts
from config.settings import CORS_ALLOWED_ORIGINS, EXPORTS_DIR, LOGGING_CONFIG

# Wire the configured logging dictConfig at module load — before any logger is
# resolved by uvicorn or this app's lifespan handler. See M4 / REVIEW-m4-cleanup.md
# for why this lives at module load rather than inside `lifespan`.
logging.config.dictConfig(LOGGING_CONFIG)
logger = logging.getLogger(__name__)


def recover_stuck_sessions():
    """Reset any sessions stuck in 'processing' state from a previous crash/restart."""
    db = SessionLocal()
    try:
        stuck = (
            db.query(DBSession)
            .filter(DBSession.status == SessionStatus.PROCESSING.value)
            .all()
        )
        for session in stuck:
            session.status = SessionStatus.FAILED.value
        if stuck:
            db.commit()
            logger.info(
                "Recovered %d stuck session(s) from 'processing' to 'failed'",
                len(stuck),
            )
    finally:
        db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan handler."""
    # Startup
    init_db()
    seed_initial_prompts()
    recover_stuck_sessions()
    yield
    # Shutdown (nothing to do)


app = FastAPI(
    title="Flashcard Generator API",
    description="API for generating and reviewing Anki flashcards from PDFs",
    version="1.0.0",
    lifespan=lifespan,
)

# Configure CORS — allowed origins are sourced from `config.settings`
# (env-driven via `CORS_ALLOWED_ORIGINS`, with sensible local-dev defaults
# for Vite on :5173 and Docker frontend on :3000). See `.env.template`.
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include API routes
app.include_router(api_router, prefix="/api/v1")

# Static files for exports
app.mount("/exports", StaticFiles(directory=str(EXPORTS_DIR)), name="exports")


@app.get("/health")
async def health_check():
    """Health check endpoint."""
    return {"status": "healthy"}
