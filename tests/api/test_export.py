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

from backend.db.models import CardStatus

# Helpers wrap conftest's `make_session` / `make_card` factories with this
# file's specifics (lecture.pdf source, anthropic provider, APPROVED card
# default for export tests). The conftest factories are in
# `tests/conftest.py` per Finding #5 in CRITIQUE.md.
#
# DESIGN NOTE: same wrapper-over-factory pattern as `tests/api/test_sessions.py`.
# Two file-specific wrappers are the steady state for now. If a third API
# test file needs its own preset, promote these to conftest as named
# factories (e.g., `make_export_session`) instead of spawning a third
# local wrapper.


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


def _seed_session(make_session, filename="lecture.pdf", display_name=None):
    """Wrapper: build an export-ready session (anthropic, lecture.pdf)."""
    return make_session(
        filename=filename,
        file_path=f"/tmp/{filename}",
        llm_provider="anthropic",
        display_name=display_name,
    )


def _seed_card(make_card, session_id, status=None, front="Q", back="A"):
    """Wrapper: build an APPROVED-by-default card with tag1."""
    return make_card(
        session_id,
        front=front,
        back=back,
        tags=["tag1"],
        status=status or CardStatus.APPROVED.value,
    )


# ---------- POST /session/{id} (CSV export) ----------


def test_export_session_returns_400_when_no_cards(
    client, db_session, export_dir, make_session
):
    s = _seed_session(make_session)
    response = client.post(f"/api/v1/export/session/{s.id}")
    assert response.status_code == 400
    assert "No cards" in response.json()["detail"]


def test_export_session_returns_404_for_missing_session(client, export_dir):
    response = client.post("/api/v1/export/session/9999")
    assert response.status_code == 404


def test_export_session_writes_csv_and_returns_metadata(
    client, db_session, export_dir, make_session, make_card
):
    s = _seed_session(make_session)
    _seed_card(make_card, s.id, front="Q1", back="A1")
    _seed_card(make_card, s.id, front="Q2", back="A2")
    # Rejected cards are excluded from export.
    _seed_card(make_card, s.id, status=CardStatus.REJECTED.value, front="bad")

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

    # The API-route download path should serve the same content. The
    # `/exports/...` URL in `download_url` is a static-files mount which
    # may or may not be wired up in TestClient; the API route at
    # `/api/v1/export/download/{filename}` is the canonical reachability
    # check and is exercised by `test_download_export_returns_csv_content`
    # using the same filename, so we don't double-probe here. We do
    # confirm the static-mount URL is well-formed.
    assert payload["download_url"] == f"/exports/{payload['filename']}"


def test_export_session_excludes_tags_when_requested(
    client, db_session, export_dir, make_session, make_card
):
    """When include_tags=False, the CSV's tags column is empty for every row.

    Asserting only on `status_code == 200` would be a false-passing test
    (the parameter could be silently ignored). Instead, parse the CSV and
    confirm the tag cell is empty.
    """
    import csv as _csv

    s = _seed_session(make_session)
    _seed_card(make_card, s.id, front="Q", back="A")

    response = client.post(
        f"/api/v1/export/session/{s.id}", json={"include_tags": False}
    )
    assert response.status_code == 200
    csv_path = export_dir / response.json()["filename"]
    assert csv_path.exists()

    with csv_path.open(newline="") as f:
        rows = list(_csv.reader(f))
    # Header is ["front", "back", "tags"]; data rows follow.
    assert rows[0] == ["front", "back", "tags"]
    assert len(rows) == 2  # header + one card
    data_row = rows[1]
    assert data_row[0] == "Q"
    assert data_row[1] == "A"
    assert data_row[2] == ""  # tags excluded


def test_export_session_includes_tags_by_default(
    client, db_session, export_dir, make_session, make_card
):
    """Mirror of the exclude-test: with include_tags omitted (default True),
    the tag column is populated. Without this control test the
    exclude-test could pass even if include_tags were always treated as
    False."""
    import csv as _csv

    s = _seed_session(make_session)
    _seed_card(make_card, s.id, front="Q", back="A")

    response = client.post(f"/api/v1/export/session/{s.id}")
    assert response.status_code == 200
    csv_path = export_dir / response.json()["filename"]
    with csv_path.open(newline="") as f:
        rows = list(_csv.reader(f))
    # Card was created with tags=["tag1"] in `_make_card`; the cell should
    # contain at least "tag1" (AnkiExporter's _format_tags joins with spaces).
    assert "tag1" in rows[1][2]


# ---------- GET /list ----------


def test_list_exports_returns_empty_when_no_files(client, export_dir):
    response = client.get("/api/v1/export/list")
    assert response.status_code == 200
    assert response.json()["exports"] == []


def test_list_exports_returns_entries_for_existing_csvs(
    client, db_session, export_dir, make_session, make_card
):
    # Generate one real export first.
    s = _seed_session(make_session)
    _seed_card(make_card, s.id)
    client.post(f"/api/v1/export/session/{s.id}")

    response = client.get("/api/v1/export/list")
    assert response.status_code == 200
    exports = response.json()["exports"]
    assert len(exports) == 1
    assert exports[0]["filename"].endswith(".csv")
    assert exports[0]["size"] > 0


# ---------- GET /download/{filename} ----------


def test_download_export_returns_csv_content(
    client, db_session, export_dir, make_session, make_card
):
    s = _seed_session(make_session)
    _seed_card(make_card, s.id, front="Q", back="A")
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
