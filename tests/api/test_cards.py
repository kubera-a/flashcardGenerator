"""
Tests for `backend/api/v1/cards.py`.

Each test goes through the FastAPI route layer to exercise the full
HTTP→service→DB chain. The `client` fixture provides the `TestClient`
with `get_db` overridden to yield the per-test in-memory session.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from backend.db.models import (
    CardRejection,
    CardStatus,
)

# Helpers `_make_session` / `_make_card` were moved to the conftest
# `make_session` / `make_card` factory fixtures (Finding #5 in
# CRITIQUE.md). Tests get them as arguments.


# ---------- GET /session/{id} ----------


def test_get_session_cards_returns_cards(client, db_session, make_session, make_card):
    s = make_session()
    make_card(s.id, front="Q1")
    make_card(s.id, front="Q2")

    response = client.get(f"/api/v1/cards/session/{s.id}")
    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 2
    assert {c["front"] for c in payload} == {"Q1", "Q2"}


def test_get_session_cards_filters_by_status(
    client, db_session, make_session, make_card
):
    s = make_session()
    make_card(s.id, status=CardStatus.APPROVED.value)
    make_card(s.id, status=CardStatus.PENDING.value)

    response = client.get(
        f"/api/v1/cards/session/{s.id}", params={"status": "approved"}
    )
    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 1
    assert payload[0]["status"] == "approved"


def test_get_session_cards_returns_404_for_missing_session(client):
    response = client.get("/api/v1/cards/session/9999")
    assert response.status_code == 404


# ---------- GET /{id} ----------


def test_get_card_detail_returns_card_with_rejections(
    client, db_session, make_session, make_card
):
    s = make_session()
    c = make_card(s.id)
    db_session.add(CardRejection(card_id=c.id, reason="r", rejection_type="unclear"))
    db_session.commit()

    response = client.get(f"/api/v1/cards/{c.id}")
    assert response.status_code == 200
    payload = response.json()
    assert payload["id"] == c.id
    assert len(payload["rejections"]) == 1
    assert payload["rejections"][0]["reason"] == "r"


def test_get_card_detail_returns_404_for_missing(client):
    response = client.get("/api/v1/cards/9999")
    assert response.status_code == 404


# ---------- PATCH /{id}/approve ----------


def test_approve_card_endpoint_returns_200_with_updated_card(
    client, db_session, make_session, make_card
):
    s = make_session()
    c = make_card(s.id)

    response = client.patch(f"/api/v1/cards/{c.id}/approve")
    assert response.status_code == 200
    assert response.json()["status"] == "approved"


def test_approve_card_endpoint_returns_404_for_missing(client):
    response = client.patch("/api/v1/cards/9999/approve")
    assert response.status_code == 404


# ---------- PATCH /{id}/reject ----------


def test_reject_card_endpoint_creates_rejection(
    client, db_session, make_session, make_card
):
    s = make_session()
    c = make_card(s.id)

    response = client.patch(
        f"/api/v1/cards/{c.id}/reject",
        json={"reason": "too vague", "rejection_type": "unclear"},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "rejected"


def test_reject_card_endpoint_returns_404_for_missing(client):
    response = client.patch(
        "/api/v1/cards/9999/reject",
        json={"reason": "x", "rejection_type": "other"},
    )
    assert response.status_code == 404


# ---------- PATCH /{id}/edit ----------


def test_edit_card_endpoint_updates_content(
    client, db_session, make_session, make_card
):
    s = make_session()
    c = make_card(s.id, front="orig", back="orig")

    response = client.patch(
        f"/api/v1/cards/{c.id}/edit",
        json={"front": "new", "back": "new", "tags": ["a"]},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["front"] == "new"
    assert payload["status"] == "edited"


def test_edit_card_endpoint_returns_404_for_missing(client):
    response = client.patch("/api/v1/cards/9999/edit", json={"front": "x", "back": "y"})
    assert response.status_code == 404


# ---------- POST /{id}/auto-correct ----------


def test_auto_correct_endpoint_uses_llm_to_improve(
    client, db_session, monkeypatch, make_session, make_card
):
    s = make_session(llm_provider="anthropic")
    c = make_card(s.id, status=CardStatus.REJECTED.value)
    db_session.add(
        CardRejection(card_id=c.id, reason="vague", rejection_type="unclear")
    )
    db_session.commit()

    fake_llm = MagicMock()
    fake_llm.generate_structured_output.return_value = {
        "front": "improved Q",
        "back": "improved A",
    }
    monkeypatch.setattr(
        "backend.services.card_service.LLMInterface", lambda **_: fake_llm
    )

    response = client.post(f"/api/v1/cards/{c.id}/auto-correct")
    assert response.status_code == 200
    payload = response.json()
    assert payload["front"] == "improved Q"
    assert payload["status"] == "pending"


def test_auto_correct_endpoint_returns_404_for_missing_card(client):
    response = client.post("/api/v1/cards/9999/auto-correct")
    assert response.status_code == 404


def test_auto_correct_endpoint_returns_400_when_no_rejection_history(
    client, db_session, monkeypatch, make_session, make_card
):
    s = make_session()
    c = make_card(s.id)  # no rejection record

    fake_llm = MagicMock()
    monkeypatch.setattr(
        "backend.services.card_service.LLMInterface", lambda **_: fake_llm
    )

    response = client.post(f"/api/v1/cards/{c.id}/auto-correct")
    assert response.status_code == 400
    assert "rejection history" in response.json()["detail"]


# ---------- POST /batch/approve ----------


def test_batch_approve_returns_processed_count(
    client, db_session, make_session, make_card
):
    s = make_session()
    ids = [make_card(s.id).id for _ in range(3)]

    response = client.post("/api/v1/cards/batch/approve", json={"card_ids": ids})
    assert response.status_code == 200
    payload = response.json()
    assert payload["processed"] == 3
    assert payload["failed"] == 0


# ---------- POST /batch/reject ----------


def test_batch_reject_creates_rejections(client, db_session, make_session, make_card):
    s = make_session()
    ids = [make_card(s.id).id for _ in range(2)]

    response = client.post(
        "/api/v1/cards/batch/reject",
        json={
            "card_ids": ids,
            "reason": "bulk",
            "rejection_type": "duplicate",
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["processed"] == 2
    assert db_session.query(CardRejection).count() == 2
