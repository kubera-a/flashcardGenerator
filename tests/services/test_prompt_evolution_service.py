"""
Tests for `backend.services.prompt_evolution_service`.

Three slices:

  1. `_analyze_rejection_patterns` — pure aggregation over rejection rows.
  2. `analyze_session_and_generate_suggestion` — the full orchestration path
     (LLM-mocked; SessionLocal patched to point at the test session).
  3. `approve_suggestion` / `reject_suggestion` / list-helpers — DB CRUD.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from backend.db.models import (
    Card,
    CardRejection,
    CardStatus,
    PromptSuggestion,
    PromptType,
    PromptVersion,
)
from backend.db.models import (
    Session as DBSession,
)
from backend.services import prompt_evolution_service as pes

# Helpers `_make_session` / `_make_card` were moved to `tests/conftest.py`
# as `make_session` / `make_card` factory fixtures (Finding #5 in
# CRITIQUE.md). The factories use `openai` and `tags=["t1"]` defaults;
# tests in this file historically used `anthropic` and `tags=[]` but no
# assertion depends on those values, so the migration is mechanical.


def _add_rejection(db, card_id, rejection_type="unclear", reason="x"):
    r = CardRejection(
        card_id=card_id,
        reason=reason,
        rejection_type=rejection_type,
    )
    db.add(r)
    db.commit()
    db.refresh(r)
    return r


# ---------- _analyze_rejection_patterns ----------


def test_analyze_rejection_patterns_empty_input(db_session):
    assert pes._analyze_rejection_patterns(db_session, []) == {}


def test_analyze_rejection_patterns_aggregates_by_type(
    db_session, seed_active_prompt, make_session, make_card
):
    s = make_session(prompt_version_id=seed_active_prompt.id)
    rejected_cards = []
    for rt, reason in [
        ("unclear", "vague q"),
        ("unclear", "ambiguous"),
        ("incorrect", "wrong fact"),
    ]:
        c = make_card(s.id, status=CardStatus.REJECTED.value)
        _add_rejection(db_session, c.id, rejection_type=rt, reason=reason)
        rejected_cards.append(c)

    patterns = pes._analyze_rejection_patterns(db_session, rejected_cards)
    assert patterns["total_rejections"] == 3
    assert patterns["type_distribution"]["unclear"] == 2
    assert patterns["type_distribution"]["incorrect"] == 1
    assert "unclear" in patterns["sample_reasons"]
    assert len(patterns["sample_reasons"]["unclear"]) == 2


# ---------- analyze_session_and_generate_suggestion ----------


_PES_MODULE = "backend.services.prompt_evolution_service"


def test_analyze_session_returns_none_when_session_missing(
    db_session, patch_session_local
):
    patch_session_local(_PES_MODULE)
    assert pes.analyze_session_and_generate_suggestion(session_id=9999) is None


def test_analyze_session_returns_none_when_no_cards(
    db_session, patch_session_local, seed_active_prompt, make_session
):
    s = make_session(prompt_version_id=seed_active_prompt.id)
    patch_session_local(_PES_MODULE)
    assert pes.analyze_session_and_generate_suggestion(session_id=s.id) is None


def test_analyze_session_returns_none_when_only_approved_cards(
    db_session,
    patch_session_local,
    monkeypatch,
    seed_active_prompt,
    make_session,
    make_card,
):
    """If there are no rejections or edits, there's nothing to learn from —
    the service short-circuits without calling the LLM."""
    s = make_session(prompt_version_id=seed_active_prompt.id)
    make_card(s.id, status=CardStatus.APPROVED.value)

    patch_session_local(_PES_MODULE)
    fake_llm = MagicMock()
    monkeypatch.setattr(f"{_PES_MODULE}.LLMInterface", lambda **_: fake_llm)

    assert pes.analyze_session_and_generate_suggestion(session_id=s.id) is None
    fake_llm.generate_structured_output.assert_not_called()


def test_analyze_session_creates_suggestion_record_on_happy_path(
    db_session,
    patch_session_local,
    monkeypatch,
    seed_active_prompt,
    make_session,
    make_card,
):
    s = make_session(prompt_version_id=seed_active_prompt.id)
    rejected = make_card(s.id, status=CardStatus.REJECTED.value)
    _add_rejection(db_session, rejected.id, "unclear", "too vague")

    patch_session_local(_PES_MODULE)
    fake_llm = MagicMock()
    fake_llm.generate_structured_output.return_value = {
        "suggested_system_prompt": "improved system",
        "suggested_user_prompt_template": "improved user",
        "reasoning": "users want more specific Qs",
    }
    monkeypatch.setattr(f"{_PES_MODULE}.LLMInterface", lambda **_: fake_llm)

    suggestion = pes.analyze_session_and_generate_suggestion(session_id=s.id)
    assert suggestion is not None
    assert suggestion.suggested_system_prompt == "improved system"
    assert suggestion.suggested_user_prompt_template == "improved user"
    assert suggestion.session_id == s.id
    assert suggestion.status == "pending"

    # And the row was actually committed.
    rows = db_session.query(PromptSuggestion).all()
    assert len(rows) == 1


def test_analyze_session_returns_none_when_llm_fails(
    db_session,
    patch_session_local,
    monkeypatch,
    seed_active_prompt,
    make_session,
    make_card,
):
    s = make_session(prompt_version_id=seed_active_prompt.id)
    rejected = make_card(s.id, status=CardStatus.REJECTED.value)
    _add_rejection(db_session, rejected.id)

    patch_session_local(_PES_MODULE)
    fake_llm = MagicMock()
    fake_llm.generate_structured_output.side_effect = RuntimeError("LLM down")
    monkeypatch.setattr(f"{_PES_MODULE}.LLMInterface", lambda **_: fake_llm)

    assert pes.analyze_session_and_generate_suggestion(session_id=s.id) is None
    assert db_session.query(PromptSuggestion).count() == 0


# ---------- approve_suggestion / reject_suggestion ----------


# Single-file helper — kept local because only this file builds
# PromptSuggestion rows. If another test file ever needs it, promote to
# conftest as `make_suggestion` (mirrors the `make_session` /
# `make_card` factories).
def _make_suggestion(db, prompt_version_id, session_id):
    sug = PromptSuggestion(
        prompt_version_id=prompt_version_id,
        session_id=session_id,
        suggested_system_prompt="new system",
        suggested_user_prompt_template="new user",
        reasoning="r",
        rejection_patterns={},
        status="pending",
    )
    db.add(sug)
    db.commit()
    db.refresh(sug)
    return sug


def test_approve_suggestion_creates_new_active_version_and_deactivates_old(
    db_session, seed_active_prompt, make_session
):
    s = make_session(prompt_version_id=seed_active_prompt.id)
    sug = _make_suggestion(db_session, seed_active_prompt.id, s.id)

    new_version = pes.approve_suggestion(db_session, sug.id)

    assert new_version.is_active is True
    assert new_version.version == seed_active_prompt.version + 1
    assert new_version.parent_version_id == seed_active_prompt.id
    assert new_version.system_prompt == "new system"

    # Old version got deactivated.
    db_session.refresh(seed_active_prompt)
    assert seed_active_prompt.is_active is False

    # Suggestion was marked approved.
    db_session.refresh(sug)
    assert sug.status == "approved"
    assert sug.reviewed_at is not None


def test_approve_suggestion_raises_for_missing_id(db_session):
    with pytest.raises(ValueError, match="not found"):
        pes.approve_suggestion(db_session, 9999)


def test_reject_suggestion_marks_status(db_session, seed_active_prompt, make_session):
    s = make_session(prompt_version_id=seed_active_prompt.id)
    sug = _make_suggestion(db_session, seed_active_prompt.id, s.id)

    result = pes.reject_suggestion(db_session, sug.id)
    assert result.status == "rejected"
    assert result.reviewed_at is not None


def test_reject_suggestion_raises_for_missing_id(db_session):
    with pytest.raises(ValueError, match="not found"):
        pes.reject_suggestion(db_session, 9999)


# ---------- list/history helpers ----------


def test_get_pending_suggestions_orders_by_created_at_desc(
    db_session, seed_active_prompt, make_session
):
    s = make_session(prompt_version_id=seed_active_prompt.id)
    sug1 = _make_suggestion(db_session, seed_active_prompt.id, s.id)
    sug2 = _make_suggestion(db_session, seed_active_prompt.id, s.id)
    sug2.status = "approved"  # should be filtered out
    db_session.commit()

    pending = pes.get_pending_suggestions(db_session)
    assert len(pending) == 1
    assert pending[0].id == sug1.id


def test_get_prompt_history_filters_by_type(db_session):
    db_session.add(
        PromptVersion(
            prompt_type=PromptType.GENERATION.value,
            system_prompt="g1",
            user_prompt_template="g1",
            version=1,
            is_active=False,
        )
    )
    db_session.add(
        PromptVersion(
            prompt_type=PromptType.VALIDATION.value,
            system_prompt="v1",
            user_prompt_template="v1",
            version=1,
            is_active=True,
        )
    )
    db_session.commit()

    gen_only = pes.get_prompt_history(
        db_session, prompt_type=PromptType.GENERATION.value
    )
    assert len(gen_only) == 1
    assert gen_only[0].prompt_type == PromptType.GENERATION.value

    all_history = pes.get_prompt_history(db_session)
    assert len(all_history) == 2
