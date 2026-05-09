# Best Practice 06 — Contract-First API Design

**Define the request and response shapes first (Pydantic schemas), keep route handlers thin, and treat the public API as the unit you can never silently change.**

---

## Why this matters in flashcardGenerator

The frontend (React) and backend (FastAPI) communicate over HTTP. The frontend's TypeScript types live in `frontend/src/types/`; the backend's Pydantic schemas live in `backend/db/schemas.py`. These two should always agree, because every route is a contract: change one side without the other and the app silently breaks.

The ROADMAP's M2-M3 acceptance criteria explicitly call out keeping FastAPI routes and frontend API contracts stable through internal refactors. M5 testing depends on the contract being pinned down well enough to assert on. M7 frontend polish depends on stable response shapes for the components that consume them.

Contract-first means: **the schema is the source of truth, not the handler implementation.** Any change to the schema is a public API change requiring versioning, migration, or a feature flag.

---

## The anti-pattern

Defining the response inline:

```python
@router.get("/sessions/{session_id}")
async def get_session(session_id: int, db: Session = Depends(get_db)):
    session = db.query(DBSession).filter(DBSession.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return {
        "id": session.id,
        "filename": session.filename,
        "status": session.status,
        # later someone adds:
        "internal_pdf_path": session.file_path,  # leak!
        # and someone else adds:
        "card_count": db.query(Card).filter(Card.session_id == session.id).count(),
    }
```

Why it's bad:

1. **No type guarantee.** The handler returns a `dict`. FastAPI won't validate fields. A typo (`"satus"` instead of `"status"`) ships unnoticed.
2. **No OpenAPI schema.** FastAPI generates `/docs` from the response_model. With a `dict`, the docs are generic.
3. **No client codegen friendly.** TypeScript types can't be generated from "dict-shaped." Your frontend manually keeps in sync.
4. **Fields appear/disappear silently.** Adding `internal_pdf_path` to the dict is a one-line change in the handler. The frontend has no way to know it's there. Sensitive fields leak.
5. **Tests are weak.** `assert response.json()["status"] == "ready"` doesn't verify the shape; it verifies one field exists with one value.

---

## The recommended pattern

### Step 1: define the schema in Pydantic

```python
# backend/db/schemas.py
from datetime import datetime
from pydantic import BaseModel, ConfigDict

class SessionResponse(BaseModel):
    """Response shape for GET /sessions/{id} and POST /sessions/."""
    model_config = ConfigDict(from_attributes=True)  # allows mapping from SQLAlchemy

    id: int
    filename: str
    display_name: str | None = None
    status: str
    source_type: str
    llm_provider: str
    total_chunks: int
    processed_chunks: int
    created_at: datetime
    completed_at: datetime | None = None
```

The schema declares:
- Every field's name.
- Every field's type.
- Which fields are optional (`| None = None`).
- That instances can be built from any object with these attributes (`from_attributes=True` — what was `orm_mode=True` in Pydantic v1).

### Step 2: the handler returns this type

```python
# backend/api/v1/sessions.py
from backend.db.schemas import SessionResponse

@router.get("/{session_id}", response_model=SessionResponse)
async def get_session(session_id: int, db: Session = Depends(get_db)):
    session = db.query(DBSession).filter(DBSession.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return session  # FastAPI converts via from_attributes
```

`response_model=SessionResponse` does three things:

1. **Validates** the returned object before serialization. Missing field → 500 with a clear error.
2. **Filters** to declared fields. If `session.file_path` exists on the SQLAlchemy model but isn't in `SessionResponse`, it's silently dropped — no leak.
3. **Documents** in OpenAPI. `/docs` shows the exact response shape with types.

### Step 3: pair with a request schema

```python
class StartGenerationRequest(BaseModel):
    selected_pages: list[int]
    use_native_pdf: bool = True
    llm_provider: str = "anthropic"

@router.post("/upload-with-pages", response_model=SessionResponse)
async def upload_with_pages(
    request: StartGenerationRequest,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    ...
```

The request body's shape is declared, validated, and shown in `/docs`. Bad request → 422 with field-by-field error messages.

### Step 4: separate read and write models when they diverge

```python
class CardCreate(BaseModel):
    """For internal card creation; never accepts id from client."""
    session_id: int
    front: str
    back: str

class CardResponse(BaseModel):
    """For GET /cards; includes id and timestamps."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    session_id: int
    front: str
    back: str
    status: str
    created_at: datetime

class CardEdit(BaseModel):
    """For PATCH /cards/{id}/edit; only mutable fields."""
    front: str
    back: str
```

Three schemas for "card" depending on what direction data flows. Never share a schema across read and write — different fields are appropriate.

---

## Versioning

flashcardGenerator already routes through `/api/v1/...` (see `backend/api/v1/router.py`). The version prefix gives you the safety to:

- Change `/api/v1/...` only in backward-compatible ways. **Adding optional fields is fine.** Removing fields, renaming fields, or changing types is a breaking change.
- Introduce `/api/v2/...` when you need a breaking change. Both versions can coexist while the frontend migrates.

Concrete rules for v1:

| Change | Backward compatible? |
|--------|---------------------|
| Add optional field | Yes |
| Add a new endpoint | Yes |
| Add a new query parameter (with default) | Yes |
| Add a value to a string enum | Yes if the frontend handles unknown values gracefully |
| Make a required field optional | Yes |
| Make an optional field required | **No** — breaks any client that doesn't send it |
| Rename a field | **No** — clients reading the old name break |
| Change a field's type | **No** |
| Remove a field | **No** |
| Remove an endpoint | **No** |
| Remove an enum value | **No** — clients written against the value break |

If the change is in the second column, it's `/api/v2/...` or a feature flag.

---

## Match TypeScript types to Pydantic schemas

`frontend/src/types/index.ts` has the TS counterpart of every backend schema:

```typescript
// frontend/src/types/index.ts
export interface Session {
  id: number;
  filename: string;
  display_name: string | null;
  status: string;
  source_type: string;
  llm_provider: string;
  total_chunks: number;
  processed_chunks: number;
  created_at: string;
  completed_at: string | null;
}
```

These should mirror `SessionResponse` field-for-field. **Drift here is the most common cause of "the frontend silently broke."**

Two ways to keep them in sync:

1. **Manual discipline.** Every PR that touches `schemas.py` also touches `types/`. Reviewer enforces. Works for a small project.
2. **Code generation.** FastAPI emits an OpenAPI JSON; tools like `openapi-typescript` generate `types/api.ts` automatically. Run as a `npm run generate-types` step or a CI check. Worth the investment past ~20 endpoints.

For flashcardGenerator's current scope (one frontend developer, ~15 routes), manual is fine. M6 testing helps catch drift — the API client tests assert on the exact response shape, so a backend change without a frontend update fails tests.

---

## Putting it together: the "add a field" workflow

Imagine you want to add `priority: int` to sessions, so the frontend can sort by priority.

1. **Schema first.** Edit `backend/db/schemas.py`:
   ```python
   class SessionResponse(BaseModel):
       ...
       priority: int = 0  # default keeps existing endpoints working
   ```
2. **DB migration.** Add `priority` to `backend/db/models.py` Session class. Add a migration in `database.py` (the `run_migrations` function follows the existing column-add pattern):
   ```python
   if "priority" not in columns:
       conn.execute(text("ALTER TABLE sessions ADD COLUMN priority INTEGER DEFAULT 0"))
   ```
3. **Backend handler.** No change needed if the handler returns the SQLAlchemy object — Pydantic picks up the new attribute via `from_attributes=True`.
4. **Frontend type.** Edit `frontend/src/types/index.ts`:
   ```typescript
   interface Session {
     ...
     priority: number;
   }
   ```
5. **Frontend usage.** Components that want priority can read it; existing components that don't read it are unaffected.

Skip step 1 (just modify the handler dict)? The frontend doesn't know the field exists; it manually edits a TypeScript type to match what it *thinks* the backend returns. Type checks pass. Runtime "where's my priority?" silently returns `undefined`. Hours of debugging.

Skip step 2 (no migration)? Existing rows have no `priority` column. The schema validation finds it missing, response is 500. Ship-blocking.

Skip step 4 (forget to update TS types)? `session.priority` in the frontend has type `unknown` if strict, or compiles silently if loose; runtime works but you lose IDE autocomplete and type-safety on the new field.

### Schema-first as a habit

The order is always: schema → handler → migration → frontend type → frontend usage. Schema first because it's the contract; everything else is implementation. If you break this order — start with handler changes, fit the schema later — you'll repeatedly forget to update one or the other.

---

## Validation at the boundary, not throughout

Pydantic validation is the boundary. Inside the backend, types are guaranteed by Pydantic (or by Python type hints). Don't re-validate.

```python
# good: trust the schema
@router.post("/sessions/")
async def upload(request: StartGenerationRequest, ...):
    # request.selected_pages is guaranteed to be list[int] here
    process_pages(request.selected_pages)

# bad: defensive re-checking
def process_pages(pages):
    if not isinstance(pages, list):
        raise ValueError("pages must be a list")
    for p in pages:
        if not isinstance(p, int):
            raise ValueError(f"page must be int, got {type(p)}")
    ...
```

The defensive checks are noise; Pydantic already enforced them. They're a code smell that says "I don't trust the boundary."

The exception is **service-internal data flow** that doesn't go through Pydantic. If `session_service.process_pdf_and_generate_cards` is called from both an API route and a CLI, the CLI may not validate the same way — there, you check at the function entry.

---

## Common Mistakes

- **Returning a dict instead of a Pydantic model.** No validation, no docs, no type-safety.
- **Sharing one schema for create and read.** Read schemas need `id` and timestamps; create schemas don't (and shouldn't accept them from the client).
- **Letting `model = SQLAlchemyModel` leak into responses without filtering.** That's how `password_hash` ends up in JSON responses elsewhere; here it could be `file_path` or a base64 PDF blob.
- **Bumping `/api/v1/` to v2 for a backward-compatible change.** Forces frontend migration for no reason. Add the field optionally first.
- **Not updating `frontend/src/types/` when adding a field.** TypeScript can't help if the type lies.
- **Treating `dict[str, Any]` as a schema.** It's a non-schema. Either model the structure or accept that you have no contract.
- **`response_model=Optional[SessionResponse]`**. If the model is the response, it should always be that shape. Use `404` for absence, not `None`.

---

## References

- FastAPI response model docs: https://fastapi.tiangolo.com/tutorial/response-model/
- Pydantic v2: https://docs.pydantic.dev/latest/
- OpenAPI codegen: https://github.com/drwpow/openapi-typescript
- The "API contract" idea (Postel's Law and friends): https://en.wikipedia.org/wiki/Robustness_principle

This codebase's relevant files:

- `backend/db/schemas.py` (Pydantic schemas — the contract)
- `backend/api/v1/sessions.py:62` (the route — `response_model=SessionResponse`)
- `frontend/src/types/index.ts` (the TS counterpart)
- `backend/api/v1/router.py` (the v1 prefix mounting point)
