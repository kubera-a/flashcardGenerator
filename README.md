# Anki Flashcard Generator

An automated system for generating high-quality Anki flashcards from PDF documents using Large Language Models.

## Features

- **PDF Processing**: Extract and clean text from PDF documents
- **Claude Native PDF Support**: Send PDFs directly to Claude for better understanding of visual elements, charts, and diagrams
- **Page Selection**: Preview PDF pages and select specific pages to generate flashcards from
- **Intelligent Card Generation**: Use LLMs to create effective question-answer pairs
- **Card Review Workflow**: Approve, reject, or edit generated cards with feedback (change your decision anytime)
- **Auto-Correction**: LLM-powered card improvement based on rejection feedback
- **Export Options**: Export to Anki or download CSV directly with save dialog
- **Prompt Evolution**: System learns from your feedback to improve future card generation
- **Anki Integration**: Export approved cards in a format ready for Anki import
- **Flexible API Support**: Works with OpenAI (GPT-4) or Anthropic (Claude) models

## Architecture

The system consists of several components:

### Backend (FastAPI)
- **Session Management**: Upload PDFs, track processing status
- **Card Management**: CRUD operations, approve/reject/edit cards
- **Prompt Evolution**: Analyze feedback and suggest prompt improvements
- **Export Service**: Generate Anki-compatible CSV files

### Frontend (React + TypeScript)
- **PDF Upload**: Drag-and-drop with page preview and selection
- **Card Review**: Interactive card review with approve/reject/edit actions
- **Prompt Management**: View and apply prompt improvement suggestions

### Core Modules
1. **PDF Processor**: Handles PDF extraction and preprocessing
2. **LLM Interface**: Communicates with LLM providers (OpenAI or Anthropic)
3. **Card Generation**: Creates flashcards from extracted content
4. **Anki Integration**: Formats and exports cards for Anki

## Documentation

In-depth references for contributors and operators:

- [ARCHITECTURE.md](./ARCHITECTURE.md) — Top-down map: directories, services, API routes, persistence boundaries, and ingress points (CLI, web UI, AnkiConnect).
- [FLOW.md](./FLOW.md) — Request lifecycles: sequence diagrams for the three ingestion paths (PDF native, PDF text-extracted, markdown ZIP with images), the session state machine, and the prompt-evolution feedback loop.
- [ROADMAP.md](./ROADMAP.md) — Milestone-by-milestone improvement plan and what's explicitly deferred.
- [docs/decisions/](./docs/decisions/) — Architecture Decision Records explaining *why* each major design choice exists (dual-provider LLM strategy, native PDF default, prompt-evolution loop, frontend stack).
- [learning-docs/](./learning-docs/) — Concept primers and best-practice notes; new contributors should read `01-end-to-end-flow.md` and `02-two-ingestion-paths.md` before touching the codebase.

## Installation

### Option 1: Docker (Recommended)

The easiest way to run the application is with Docker Compose, which handles all dependencies automatically.

**Prerequisites:**
- Docker and Docker Compose

**Setup:**

```bash
# Clone the repository
git clone https://github.com/yourusername/flashcardgenerator.git
cd flashcardgenerator

# Create .env file with your API keys
cp .env.template .env
# Edit .env with your API keys (OPENAI_API_KEY and/or ANTHROPIC_API_KEY)

# Build and start the containers
docker compose up --build
```

Open http://localhost:3000 in your browser.

To stop the application:
```bash
docker compose down
```

### Option 2: Local Development

For development or if you prefer not to use Docker.

**Prerequisites:**
- Python 3.12+
- Node.js 18+
- UV (for Python package management)
- Poppler (for PDF thumbnail generation):
  - macOS: `brew install poppler`
  - Ubuntu/Debian: `apt-get install poppler-utils`
  - Windows: Download from [poppler releases](https://github.com/osber/poppler-windows/releases)

**Backend Setup:**

```bash
# Clone the repository
git clone https://github.com/yourusername/flashcardgenerator.git
cd flashcardgenerator

# Create and activate a virtual environment with UV
uv venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install dependencies
uv sync

# Create .env file with your API keys
cp .env.template .env
# Edit .env with your API keys (OPENAI_API_KEY and/or ANTHROPIC_API_KEY)
```

**Frontend Setup:**

```bash
cd frontend
npm install
```

## Usage

### Running with Docker

```bash
docker compose up
```

Open http://localhost:3000 in your browser.

### Running Locally (Development)

Start the backend server:

```bash
# From the project root
uv run uvicorn backend.main:app --reload
```

Start the frontend development server (in a separate terminal):

```bash
cd frontend
npm run dev
```

Open http://localhost:5173 in your browser.

### Web Interface Workflow

1. **Upload PDF**: Drag and drop a PDF or click to select
2. **Select Pages**: Preview pages and select which ones to generate cards from
3. **Choose Provider**:
   - **Anthropic (Claude)**: Uses native PDF support for better visual understanding
   - **OpenAI (GPT-4)**: Uses text extraction
4. **Generate Cards**: Click to start generation
5. **Review Cards**: Approve, reject (with feedback), or edit each card
   - You can change your decision at any time (approve a rejected card, reject an approved card)
   - Finalized sessions can still be viewed and cards re-exported
6. **Finalize Session**: Triggers prompt evolution analysis
7. **Export**: Download approved cards as Anki-compatible CSV
   - "Export to Anki" opens the file in a new tab
   - "Download CSV" triggers a save dialog to choose the download location

### Command Line Interface

Generate flashcards from a PDF document:

```bash
uv run python -m cli generate path/to/document.pdf --llm anthropic --max-cards 50
```

Check if your API keys are configured correctly:

```bash
uv run python -m cli check-api --llm anthropic
```

### CLI Options

- `--output`, `-o`: Specify the output file path
- `--llm`: Choose the LLM provider ('openai' or 'anthropic')
- `--max-cards`: Set the maximum number of cards to generate
- `--verbose`, `-v`: Enable verbose output

### Running tests

The backend test suite covers `LLMInterface` (with all SDK calls mocked),
the `card_service` / `pdf_service` / `prompt_service` /
`prompt_evolution_service` business logic, and the `sessions` / `cards` /
`export` API routers. No real network calls are made — tests run offline
in well under a second.

```bash
# Quick suite: just pass/fail and timings
uv run pytest -q

# With coverage summary (lines and missing line numbers)
uv run pytest --cov=modules --cov=backend --cov-report=term-missing

# Single file or single test
uv run pytest tests/test_llm_interface.py
uv run pytest tests/api/test_sessions.py::test_get_session_returns_404_for_missing
```

For environments without UV, the venv interpreter works directly:

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest --cov=modules --cov=backend --cov-report=term-missing
```

Test configuration lives in `pyproject.toml` under `[tool.pytest.ini_options]`
(test paths, asyncio mode, warning filters) and `[tool.coverage.run]` /
`[tool.coverage.report]` (source roots, `omit` list, missing-line output).

The shared fixtures (in-memory SQLite per test, FastAPI `TestClient` with
`get_db` dependency overrides, `MagicMock`-based Anthropic / OpenAI client
fixtures, autouse `time.sleep` short-circuit, `make_session` / `make_card`
DB-row factories) live in `tests/conftest.py`. See
`learning-docs/06-pytest-fixtures-sdk-mocking.md` for the design notes.

**Note on coverage numbers.** The headline coverage on
`backend/api/v1/sessions.py` (~40%) and `backend/api/v1/export.py` (~37%)
reflects only the *non-upload, non-AnkiConnect* routes. The upload-PDF
and AnkiConnect-export branches are intentionally out of M5's scope —
they require filesystem and live-HTTP test fixtures that are tracked
for a separate milestone. The covered surface (list, get, status,
rename, finalize, delete; CSV export, list, download) is healthy.

`session_service` and the `images` / `prompts` API routers are intentionally
not covered yet; see `REVIEW-m5-tests.md` (when present) for the residual
gap and follow-up plan.

#### Frontend tests

The frontend test suite uses [vitest](https://vitest.dev/) with React
Testing Library and jsdom. It currently covers the API client (request
shapes for `sessionsApi` / `cardsApi`) and smoke-renders for `HomePage`
and `UploadPage`. All `axios` calls are mocked at the module boundary —
no real network traffic.

```bash
# Watch mode (re-runs on save)
npm --prefix frontend test

# Single run, exits non-zero on failure (use this in CI)
npm --prefix frontend run test:run

# Coverage report (text + html)
npm --prefix frontend run test:coverage
```

Test wrappers live in `frontend/src/test/render-with-providers.tsx` —
import `renderWithProviders` from there to render any component that
needs the `QueryClientProvider` or a `MemoryRouter` (every page does).
Each render builds a fresh `QueryClient` with retries disabled so failed
mocks fail fast. See `learning-docs/07-vitest-react-testing-library.md`
for the design notes and worked examples.

## Configuration

The project uses a modular configuration system:

- LLM parameters (models, temperature, tokens) are configured in `config/settings.py`
- Anki export settings (default deck, tags) can be customized
- Processing options like chunk size and cards per chunk can be adjusted

## Project Structure

```
flashcardgenerator/
├── backend/               # FastAPI backend
│   ├── api/v1/            # API endpoints
│   ├── db/                # Database models and schemas
│   ├── services/          # Business logic
│   └── main.py            # FastAPI app
├── frontend/              # React frontend
│   ├── src/
│   │   ├── pages/         # Page components
│   │   ├── api/           # API client
│   │   └── types/         # TypeScript types
│   └── package.json
├── modules/               # Core modules
│   ├── pdf_processor.py   # PDF text extraction
│   ├── llm_interface.py   # LLM API integration
│   ├── card_generation.py # Flashcard creation
│   └── anki_integration.py # Anki export
├── config/                # Configuration settings
├── data/                  # SQLite database and uploads
├── cli.py                 # Command-line interface
├── pyproject.toml         # Python dependencies
└── .env                   # Environment variables
```

## Native PDF Support

When using Anthropic (Claude), the system can send PDFs directly to the API instead of extracting text. This provides:

- Better understanding of visual elements (charts, diagrams, tables)
- More accurate content extraction
- Support for complex layouts

The native PDF feature:
- Supports up to 100 pages per request
- Maximum file size of 32MB
- Can be toggled on/off in the upload UI

## Importing Cards into Anki

1. Open Anki on your computer
2. Click "Import File" from the main screen
3. Select the generated CSV file
4. Configure the import settings as described in the generated instructions file
5. Click "Import"

## License

To be filled

## Acknowledgements

This project uses the following technologies:

- [OpenAI API](https://openai.com/api/) and [Anthropic API](https://anthropic.com/) for LLM capabilities
- [FastAPI](https://fastapi.tiangolo.com/) for the backend API
- [React](https://react.dev/) for the frontend
- [PyPDF2](https://pypi.org/project/PyPDF2/) and [pdfminer.six](https://pypi.org/project/pdfminer.six/) for PDF processing
- [pdf2image](https://pypi.org/project/pdf2image/) for PDF thumbnail generation
- [SQLAlchemy](https://www.sqlalchemy.org/) for database ORM
- [Click](https://click.palletsprojects.com/) for the command-line interface
- [Pydantic](https://pydantic-docs.helpmanual.io/) for data validation
- [UV](https://github.com/astral-sh/uv) for Python environment management
