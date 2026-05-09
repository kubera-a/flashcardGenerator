"""
Tests for `backend.services.card_service`.

These exercise the pure-DB and LLM-mocked operations on cards: approve,
reject (with rejection record), edit (with original-text preservation),
auto-correct (LLM-mocked), and the batch operations. 404 paths are
exercised via `ValueError`.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from backend.db.models import Card, CardRejection, CardStatus
from backend.db.models import Session as DBSession
from backend.db.schemas import CardEditRequest, CardRejectRequest, RejectionType
from backend.services import card_service

# ---------- Local helpers ----------


def _make_session(db, llm_provider="openai") -> DBSession:
    """Insert a minimal session row so cards have a valid foreign key."""
    s = DBSession(
        filename="test.pdf",
        file_path="/tmp/test.pdf",
        llm_provider=llm_provider,
    )
    db.add(s)
    db.commit()
    db.refresh(s)
    return s


def _make_card(db, session_id, front="Q", back="A", status=None) -> Card:
    c = Card(
        session_id=session_id,
        front=front,
        back=back,
        tags=["t1"],
        status=status or CardStatus.PENDING.value,
    )
    db.add(c)
    db.commit()
    db.refresh(c)
    return c


# ---------- get_card / get_cards_for_session ----------


def test_get_card_returns_card(db_session):
    s = _make_session(db_session)
    c = _make_card(db_session, s.id)
    found = card_service.get_card(db_session, c.id)
    assert found is not None
    assert found.id == c.id


def test_get_card_returns_none_for_missing(db_session):
    assert card_service.get_card(db_session, 9999) is None


def test_get_cards_for_session_filters_by_status(db_session):
    s = _make_session(db_session)
    _make_card(db_session, s.id, status=CardStatus.APPROVED.value)
    _make_card(db_session, s.id, status=CardStatus.REJECTED.value)
    _make_card(db_session, s.id, status=CardStatus.PENDING.value)

    all_cards = card_service.get_cards_for_session(db_session, s.id)
    approved_only = card_service.get_cards_for_session(
        db_session, s.id, status=CardStatus.APPROVED.value
    )
    assert len(all_cards) == 3
    assert len(approved_only) == 1
    assert approved_only[0].status == CardStatus.APPROVED.value


# ---------- approve_card ----------


def test_approve_card_sets_status_and_reviewed_at(db_session):
    s = _make_session(db_session)
    c = _make_card(db_session, s.id)
    assert c.reviewed_at is None

    result = card_service.approve_card(db_session, c.id)
    assert result.status == CardStatus.APPROVED.value
    assert result.reviewed_at is not None


def test_approve_card_raises_for_missing_id(db_session):
    with pytest.raises(ValueError, match="not found"):
        card_service.approve_card(db_session, 9999)


# ---------- reject_card ----------


def test_reject_card_creates_rejection_record(db_session):
    s = _make_session(db_session)
    c = _make_card(db_session, s.id)
    request = CardRejectRequest(
        reason="too vague", rejection_type=RejectionType.UNCLEAR
    )

    result = card_service.reject_card(db_session, c.id, request)
    assert result.status == CardStatus.REJECTED.value
    assert result.reviewed_at is not None

    rejections = db_session.query(CardRejection).filter_by(card_id=c.id).all()
    assert len(rejections) == 1
    assert rejections[0].reason == "too vague"
    assert rejections[0].rejection_type == RejectionType.UNCLEAR.value


def test_reject_card_raises_for_missing_id(db_session):
    request = CardRejectRequest(reason="x", rejection_type=RejectionType.OTHER)
    with pytest.raises(ValueError, match="not found"):
        card_service.reject_card(db_session, 9999, request)


# ---------- edit_card ----------


def test_edit_card_preserves_original_on_first_edit(db_session):
    s = _make_session(db_session)
    c = _make_card(db_session, s.id, front="orig front", back="orig back")
    request = CardEditRequest(front="new front", back="new back", tags=["a"])

    result = card_service.edit_card(db_session, c.id, request)
    assert result.front == "new front"
    assert result.back == "new back"
    assert result.tags == ["a"]
    assert result.original_front == "orig front"
    assert result.original_back == "orig back"
    assert result.status == CardStatus.EDITED.value


def test_edit_card_does_not_overwrite_originals_on_second_edit(db_session):
    s = _make_session(db_session)
    c = _make_card(db_session, s.id, front="v1", back="v1")
    card_service.edit_card(db_session, c.id, CardEditRequest(front="v2", back="v2"))
    card_service.edit_card(db_session, c.id, CardEditRequest(front="v3", back="v3"))

    db_session.refresh(c)
    assert c.front == "v3"
    assert c.original_front == "v1"  # preserved from first edit, not overwritten


def test_edit_card_raises_for_missing_id(db_session):
    with pytest.raises(ValueError, match="not found"):
        card_service.edit_card(db_session, 9999, CardEditRequest(front="x", back="y"))


# ---------- auto_correct_card ----------


def test_auto_correct_card_uses_llm_to_improve(db_session, monkeypatch):
    s = _make_session(db_session)
    c = _make_card(db_session, s.id, front="vague Q", back="vague A")
    # First reject the card so there's a rejection to base correction on.
    rejection = CardRejection(
        card_id=c.id,
        reason="too vague",
        rejection_type=RejectionType.UNCLEAR.value,
    )
    db_session.add(rejection)
    c.status = CardStatus.REJECTED.value
    db_session.commit()

    # Mock LLMInterface.generate_structured_output to return a fixed correction.
    fake_llm = MagicMock()
    fake_llm.generate_structured_output.return_value = {
        "front": "improved Q",
        "back": "improved A",
    }
    monkeypatch.setattr(
        "backend.services.card_service.LLMInterface", lambda **_: fake_llm
    )

    result = card_service.auto_correct_card(db_session, c.id)
    assert result.front == "improved Q"
    assert result.back == "improved A"
    assert result.status == CardStatus.PENDING.value  # back to pending for re-review
    assert result.original_front == "vague Q"

    db_session.refresh(rejection)
    assert rejection.auto_corrected is True


def test_auto_correct_raises_when_no_rejection_history(db_session, monkeypatch):
    s = _make_session(db_session)
    c = _make_card(db_session, s.id)
    # No rejection record — auto_correct should refuse.
    fake_llm = MagicMock()
    monkeypatch.setattr(
        "backend.services.card_service.LLMInterface", lambda **_: fake_llm
    )
    with pytest.raises(ValueError, match="no rejection history"):
        card_service.auto_correct_card(db_session, c.id)


def test_auto_correct_raises_for_missing_card(db_session):
    with pytest.raises(ValueError, match="not found"):
        card_service.auto_correct_card(db_session, 9999)


def test_auto_correct_wraps_llm_failure(db_session, monkeypatch):
    """If the LLM raises, the service translates it into a ValueError so the
    API layer can surface a clean 400."""
    s = _make_session(db_session)
    c = _make_card(db_session, s.id, status=CardStatus.REJECTED.value)
    db_session.add(
        CardRejection(
            card_id=c.id,
            reason="bad",
            rejection_type=RejectionType.UNCLEAR.value,
        )
    )
    db_session.commit()

    fake_llm = MagicMock()
    fake_llm.generate_structured_output.side_effect = RuntimeError("LLM down")
    monkeypatch.setattr(
        "backend.services.card_service.LLMInterface", lambda **_: fake_llm
    )

    with pytest.raises(ValueError, match="Failed to auto-correct"):
        card_service.auto_correct_card(db_session, c.id)


# ---------- batch operations ----------


def test_batch_approve_processes_all_provided_ids(db_session):
    s = _make_session(db_session)
    ids = [_make_card(db_session, s.id).id for _ in range(3)]

    result = card_service.batch_approve_cards(db_session, ids)
    assert result["processed"] == 3
    assert result["failed"] == 0

    cards = card_service.get_cards_for_session(db_session, s.id)
    assert all(c.status == CardStatus.APPROVED.value for c in cards)


def test_batch_approve_counts_failures_for_missing_ids(db_session):
    s = _make_session(db_session)
    ok = _make_card(db_session, s.id).id

    result = card_service.batch_approve_cards(db_session, [ok, 9999, 8888])
    assert result["processed"] == 1
    assert result["failed"] == 2


def test_batch_reject_creates_one_rejection_per_card(db_session):
    s = _make_session(db_session)
    ids = [_make_card(db_session, s.id).id for _ in range(2)]

    result = card_service.batch_reject_cards(
        db_session, ids, reason="bulk reject", rejection_type="duplicate"
    )
    assert result["processed"] == 2
    assert result["failed"] == 0

    rejections = db_session.query(CardRejection).all()
    assert len(rejections) == 2
    assert all(r.reason == "bulk reject" for r in rejections)
