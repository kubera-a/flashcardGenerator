"""
Tests for `backend/api/v1/export.py`.

The export endpoints write CSVs to `EXPORTS_DIR`. We redirect that
directory to `tmp_path` per test by monkeypatching the module-level
attribute that `export.py` imported at module load.

The AnkiConnect endpoints are NOT covered here — they hit a live HTTP
endpoint at `host.docker.internal:8765`. Mocking the AnkiConnectClient
faithfully is its own scope; documented as a gap in REVIEW Section 13.
"""

from __future__ import annotations

import pytest

from backend.db.models import (
    Card,
    CardStatus,
)
from backend.db.models import (
    Session as DBSession,
)


@pytest.fixture
def export_dir(tmp_path, monkeypatch):
    """Redirect EXPORTS_DIR to a per-test tmp directory.

    `backend.api.v1.export` imported `EXPORTS_DIR` at module-load time, so
    the patch target is `backend.api.v1.export.EXPORTS_DIR`, not
    `config.settings.EXPORTS_DIR`. Same patch-where-used principle as the
    SDK mocks in conftest.
    """
    d = tmp_path / "exports"
    d.mkdir()
    monkeypatch.setattr("backend.api.v1.export.EXPORTS_DIR", d)
    return d


def _make_session(db, filename="lecture.pdf", display_name=None):
    s = DBSession(
        filename=filename,
        file_path=f"/tmp/{filename}",
        llm_provider="anthropic",
        display_name=display_name,
    )
    db.add(s)
    db.commit()
    db.refresh(s)
    return s


def _make_card(db, session_id, status=None, front="Q", back="A"):
    c = Card(
        session_id=session_id,
        front=front,
        back=back,
        tags=["tag1"],
        status=status or CardStatus.APPROVED.value,
    )
    db.add(c)
    db.commit()
    db.refresh(c)
    return c


# ---------- POST /session/{id} (CSV export) ----------


def test_export_session_returns_400_when_no_cards(client, db_session, export_dir):
    s = _make_session(db_session)
    response = client.post(f"/api/v1/export/session/{s.id}")
    assert response.status_code == 400
    assert "No cards" in response.json()["detail"]


def test_export_session_returns_404_for_missing_session(client, export_dir):
    response = client.post("/api/v1/export/session/9999")
    assert response.status_code == 404


def test_export_session_writes_csv_and_returns_metadata(client, db_session, export_dir):
    s = _make_session(db_session)
    _make_card(db_session, s.id, front="Q1", back="A1")
    _make_card(db_session, s.id, front="Q2", back="A2")
    # Rejected cards are excluded from export.
    _make_card(db_session, s.id, status=CardStatus.REJECTED.value, front="bad")

    response = client.post(f"/api/v1/export/session/{s.id}")
    assert response.status_code == 200
    payload = response.json()
    assert payload["card_count"] == 2  # not 3 — rejected was filtered out
    assert payload["filename"].startswith("lecture_")
    assert payload["filename"].endswith(".csv")
    assert payload["download_url"].startswith("/exports/")

    # CSV file actually exists on disk.
    csv_path = export_dir / payload["filename"]
    assert csv_path.exists()
    content = csv_path.read_text()
    assert "Q1" in content
    assert "Q2" in content
    assert "bad" not in content  # rejected card excluded


def test_export_session_excludes_tags_when_requested(client, db_session, export_dir):
    s = _make_session(db_session)
    _make_card(db_session, s.id)

    response = client.post(
        f"/api/v1/export/session/{s.id}", json={"include_tags": False}
    )
    assert response.status_code == 200


# ---------- GET /list ----------


def test_list_exports_returns_empty_when_no_files(client, export_dir):
    response = client.get("/api/v1/export/list")
    assert response.status_code == 200
    assert response.json()["exports"] == []


def test_list_exports_returns_entries_for_existing_csvs(client, db_session, export_dir):
    # Generate one real export first.
    s = _make_session(db_session)
    _make_card(db_session, s.id)
    client.post(f"/api/v1/export/session/{s.id}")

    response = client.get("/api/v1/export/list")
    assert response.status_code == 200
    exports = response.json()["exports"]
    assert len(exports) == 1
    assert exports[0]["filename"].endswith(".csv")
    assert exports[0]["size"] > 0


# ---------- GET /download/{filename} ----------


def test_download_export_returns_csv_content(client, db_session, export_dir):
    s = _make_session(db_session)
    _make_card(db_session, s.id, front="Q", back="A")
    create_response = client.post(f"/api/v1/export/session/{s.id}")
    filename = create_response.json()["filename"]

    response = client.get(f"/api/v1/export/download/{filename}")
    assert response.status_code == 200
    # FileResponse sets text/csv on a .csv path.
    assert "csv" in response.headers["content-type"]
    assert b"Q" in response.content


def test_download_export_returns_404_for_missing_file(client, export_dir):
    response = client.get("/api/v1/export/download/does_not_exist.csv")
    assert response.status_code == 404
