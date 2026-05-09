"""
Tests for `backend.services.prompt_service`.

These cover the active-prompt lookup helpers and the metric-update path.
`seed_initial_prompts` builds its own DB session via `SessionLocal` for
use in `lifespan`; we patch that to point at the test session.
"""

from __future__ import annotations

import pytest

from backend.db.models import PromptType, PromptVersion
from backend.services import prompt_service

# ---------- seed_initial_prompts ----------


def test_seed_initial_prompts_inserts_two_active_rows(db_session, patch_session_local):
    """First-time seed: one generation prompt, one validation prompt, both active."""
    patch_session_local("backend.services.prompt_service")

    prompt_service.seed_initial_prompts()

    rows = db_session.query(PromptVersion).all()
    assert len(rows) == 2
    types = {r.prompt_type for r in rows}
    assert types == {PromptType.GENERATION.value, PromptType.VALIDATION.value}
    assert all(r.is_active for r in rows)
    assert all(r.version == 1 for r in rows)


def test_seed_initial_prompts_skips_when_any_prompt_exists(
    db_session, patch_session_local, seed_active_prompt
):
    """Documents the actual short-circuit behaviour: `seed_initial_prompts`
    checks `db.query(PromptVersion).first()` and returns if ANY row exists.
    It does NOT verify both generation+validation prompts are present —
    a single existing prompt is enough to skip the seed.

    This is intentionally narrower than "true idempotency" (which would
    fix-up missing prompts). If the contract evolves to "ensure both
    types exist," this test should be replaced with one that seeds an
    incomplete state and asserts the missing type gets added.
    """
    patch_session_local("backend.services.prompt_service")

    before = db_session.query(PromptVersion).count()
    assert before == 1  # just the seed_active_prompt fixture's row
    prompt_service.seed_initial_prompts()
    after = db_session.query(PromptVersion).count()
    assert after == 1  # short-circuit: no second insert because >=1 row already exists


# ---------- get_active_prompt / get_active_prompts ----------


def test_get_active_prompt_returns_active_row(db_session, seed_active_prompt):
    found = prompt_service.get_active_prompt(db_session, PromptType.GENERATION)
    assert found is not None
    assert found.id == seed_active_prompt.id


def test_get_active_prompt_ignores_inactive_rows(db_session):
    inactive = PromptVersion(
        prompt_type=PromptType.GENERATION.value,
        system_prompt="old",
        user_prompt_template="old",
        version=1,
        is_active=False,
    )
    db_session.add(inactive)
    db_session.commit()

    assert prompt_service.get_active_prompt(db_session, PromptType.GENERATION) is None


def test_get_active_prompt_returns_none_when_no_match(db_session):
    assert prompt_service.get_active_prompt(db_session, PromptType.VALIDATION) is None


def test_get_active_prompts_returns_both_types(db_session):
    db_session.add(
        PromptVersion(
            prompt_type=PromptType.GENERATION.value,
            system_prompt="g",
            user_prompt_template="g",
            version=1,
            is_active=True,
        )
    )
    db_session.add(
        PromptVersion(
            prompt_type=PromptType.VALIDATION.value,
            system_prompt="v",
            user_prompt_template="v",
            version=1,
            is_active=True,
        )
    )
    db_session.commit()

    result = prompt_service.get_active_prompts(db_session)
    assert result["generation"].system_prompt == "g"
    assert result["validation"].system_prompt == "v"


# ---------- update_prompt_metrics ----------


def test_update_prompt_metrics_aggregates_counts_and_recomputes_rate(
    db_session, seed_active_prompt
):
    prompt_service.update_prompt_metrics(
        db_session,
        prompt_version_id=seed_active_prompt.id,
        cards_generated=10,
        approved=7,
        rejected=3,
    )
    db_session.refresh(seed_active_prompt)
    assert seed_active_prompt.total_cards_generated == 10
    assert seed_active_prompt.approved_cards == 7
    assert seed_active_prompt.rejected_cards == 3
    assert seed_active_prompt.approval_rate == pytest.approx(0.7)


def test_update_prompt_metrics_accumulates_across_calls(db_session, seed_active_prompt):
    """Two calls with different counts should sum, not overwrite."""
    prompt_service.update_prompt_metrics(
        db_session, seed_active_prompt.id, approved=5, rejected=5
    )
    prompt_service.update_prompt_metrics(
        db_session, seed_active_prompt.id, approved=3, rejected=2
    )
    db_session.refresh(seed_active_prompt)
    assert seed_active_prompt.approved_cards == 8
    assert seed_active_prompt.rejected_cards == 7
    assert seed_active_prompt.approval_rate == pytest.approx(8 / 15)


def test_update_prompt_metrics_skips_zero_total(db_session, seed_active_prompt):
    """When approved + rejected == 0, approval_rate stays at its default
    (no DivisionByZero, no NaN)."""
    prompt_service.update_prompt_metrics(
        db_session,
        seed_active_prompt.id,
        cards_generated=10,
        approved=0,
        rejected=0,
    )
    db_session.refresh(seed_active_prompt)
    assert seed_active_prompt.approval_rate == 0.0


def test_update_prompt_metrics_silently_no_ops_for_missing_id(db_session):
    """Calling with a non-existent id doesn't raise — useful when the row
    might have been deleted between fetch and update in concurrent flows."""
    prompt_service.update_prompt_metrics(db_session, prompt_version_id=9999, approved=1)
    # Just shouldn't raise; nothing to assert beyond that.
