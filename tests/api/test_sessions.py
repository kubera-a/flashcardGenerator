"""
Tests for `backend/api/v1/sessions.py`.

Each test uses the `client` fixture from conftest.py: a FastAPI
`TestClient` whose `get_db` dependency is overridden to yield the
per-test in-memory SQLite session. We seed the DB directly via
`db_session`, then assert on `client.get(...)` / `client.patch(...)` /
`client.delete(...)` responses.

We don't exercise file-upload endpoints in this round — those bring in
live filesystem writes (`UPLOADS_DIR`, etc.) and a `BackgroundTasks`
chain that pulls in `process_pdf_and_generate_cards` (session-service
territory). The non-upload routes are the ones M5 commits to.
"""

from __future__ import annotations

from backend.db.models import (
    Card,
    CardStatus,
    SessionStatus,
)
from backend.db.models import (
    Session as DBSession,
)

# Local helper wraps the conftest `make_session` factory with this file's
# session-specific defaults (lecture.pdf, anthropic provider, READY status,
# 5 chunks). The shared factory is in `tests/conftest.py` per Finding #5
# in CRITIQUE.md; this thin wrapper keeps every test in this file from
# having to repeat the overrides.
#
# DESIGN NOTE: this wrapper-over-factory pattern is duplicated in
# `tests/api/test_export.py`. If a third API test file ever needs its
# own session-defaults preset, prefer promoting these wrappers to
# conftest as named factories (e.g., `make_processing_session`,
# `make_export_session`) rather than spawning a third local wrapper.
# Two locals are tolerable; three is duplication.

_SESSIONS_DEFAULTS = {
    "filename": "lecture.pdf",
    "file_path": "/tmp/lecture.pdf",
    "llm_provider": "anthropic",
    "status": SessionStatus.READY.value,
    "total_chunks": 5,
    "processed_chunks": 5,
}


def _seed_session(make_session, **overrides):
    """Wrapper: apply this file's session-specific defaults, then any overrides."""
    args = {**_SESSIONS_DEFAULTS, **overrides}
    return make_session(**args)


# ---------- GET / (list_sessions) ----------


def test_list_sessions_returns_empty_list_when_no_sessions(client):
    response = client.get("/api/v1/sessions/")
    assert response.status_code == 200
    assert response.json() == []


def test_list_sessions_returns_sessions_with_stats(client, db_session, make_session):
    s = _seed_session(make_session)
    db_session.add_all(
        [
            Card(
                session_id=s.id,
                front="Q1",
                back="A1",
                tags=[],
                status=CardStatus.APPROVED.value,
            ),
            Card(
                session_id=s.id,
                front="Q2",
                back="A2",
                tags=[],
                status=CardStatus.PENDING.value,
            ),
        ]
    )
    db_session.commit()

    response = client.get("/api/v1/sessions/")
    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 1
    assert payload[0]["id"] == s.id
    assert payload[0]["card_count"] == 2
    assert payload[0]["approved_count"] == 1
    assert payload[0]["pending_count"] == 1


# ---------- GET /{id} ----------


def test_get_session_returns_404_for_missing(client):
    response = client.get("/api/v1/sessions/9999")
    assert response.status_code == 404


def test_get_session_returns_session_with_stats(client, db_session, make_session):
    s = _seed_session(make_session, filename="alpha.pdf")
    response = client.get(f"/api/v1/sessions/{s.id}")
    assert response.status_code == 200
    payload = response.json()
    assert payload["filename"] == "alpha.pdf"
    assert payload["card_count"] == 0


# ---------- GET /{id}/status ----------


def test_get_session_status_returns_progress_percent(client, db_session, make_session):
    s = _seed_session(make_session, total_chunks=10, processed_chunks=4)
    response = client.get(f"/api/v1/sessions/{s.id}/status")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == s.status
    assert payload["progress_percent"] == 40.0


def test_get_session_status_handles_zero_chunks(client, db_session, make_session):
    """Avoid DivisionByZero when total_chunks is 0 (right after upload)."""
    s = _seed_session(make_session, total_chunks=0, processed_chunks=0)
    response = client.get(f"/api/v1/sessions/{s.id}/status")
    assert response.status_code == 200
    assert response.json()["progress_percent"] == 0.0


def test_get_session_status_returns_404_for_missing(client):
    response = client.get("/api/v1/sessions/9999/status")
    assert response.status_code == 404


# ---------- PATCH /{id}/rename ----------


def test_rename_session_updates_display_name(client, db_session, make_session):
    s = _seed_session(make_session)
    response = client.patch(
        f"/api/v1/sessions/{s.id}/rename",
        json={"display_name": "  My Lecture Notes  "},
    )
    assert response.status_code == 200
    assert response.json()["display_name"] == "My Lecture Notes"  # stripped


def test_rename_session_returns_404_for_missing(client):
    response = client.patch("/api/v1/sessions/9999/rename", json={"display_name": "X"})
    assert response.status_code == 404


# ---------- POST /{id}/finalize ----------


def test_finalize_session_marks_finalized(
    client, db_session, seed_active_prompt, make_session
):
    s = _seed_session(make_session, prompt_version_id=seed_active_prompt.id)
    response = client.post(f"/api/v1/sessions/{s.id}/finalize")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == SessionStatus.FINALIZED.value


def test_finalize_session_returns_400_when_already_finalized(
    client, db_session, seed_active_prompt, make_session
):
    s = _seed_session(
        make_session,
        prompt_version_id=seed_active_prompt.id,
        status=SessionStatus.FINALIZED.value,
    )
    response = client.post(f"/api/v1/sessions/{s.id}/finalize")
    assert response.status_code == 400


def test_finalize_session_returns_404_for_missing(client):
    response = client.post("/api/v1/sessions/9999/finalize")
    assert response.status_code == 404


# ---------- DELETE /{id} ----------


def test_delete_session_returns_204_and_removes_row(client, db_session, make_session):
    s = _seed_session(make_session)
    response = client.delete(f"/api/v1/sessions/{s.id}")
    assert response.status_code == 200
    assert response.json() == {"message": "Session deleted successfully"}

    # Row gone.
    assert db_session.query(DBSession).filter_by(id=s.id).first() is None


def test_delete_session_cascades_to_cards(client, db_session, make_session):
    s = _seed_session(make_session)
    db_session.add(Card(session_id=s.id, front="Q", back="A", tags=[]))
    db_session.commit()

    client.delete(f"/api/v1/sessions/{s.id}")

    # Cascade should have deleted the card.
    assert db_session.query(Card).filter_by(session_id=s.id).first() is None


def test_delete_session_returns_404_for_missing(client):
    response = client.delete("/api/v1/sessions/9999")
    assert response.status_code == 404
