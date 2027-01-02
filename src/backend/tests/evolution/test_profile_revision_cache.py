"""Active profiles are loaded once per capability revision; profile writes move it."""

import pytest

from core.foundation.db.models.evolution import EvolutionAgentProfile
from core.evolution.profiles import agent_profile, profile_selection


@pytest.fixture
def calls(monkeypatch):
    """Records each parse of the profile store and each tenant lookup."""
    loads, tenants = [], []
    real = profile_selection._load_active_profiles
    monkeypatch.setattr(
        profile_selection, "_load_active_profiles", lambda: loads.append(1) or real()
    )
    monkeypatch.setattr(
        profile_selection, "tenant_of", lambda user_id: tenants.append(user_id) or "acme"
    )
    return loads, tenants


def _publish(db, *, scope=None, turns=12):
    profile = agent_profile.builtin_profile()
    profile.profile_id = "finance"
    profile.task_types = ["finance"]
    profile.scope = scope or {}
    profile.max_react_turns = turns
    row = EvolutionAgentProfile(
        profile_id="finance",
        version="v1",
        task_types=["finance"],
        scope=profile.scope,
        payload=profile.to_dict(),
        is_active=True,
    )
    db.add(row)
    db.commit()
    return row


def test_turns_reuse_parsed_profiles_until_a_profile_write(db, calls):
    loads, tenants = calls
    row = _publish(db)

    for _ in range(5):  # five turns
        assert profile_selection.load_active_profile(task_type="finance", user_id="u").max_react_turns == 12
    assert len(loads) == 1
    # No tenant-scoped profile: the subject's tenant is never looked up.
    assert tenants == []

    row.is_active = False
    db.commit()  # the write hook moves the revision; this worker sees it at once
    assert profile_selection.load_active_profile(task_type="finance", user_id="u").profile_id == "builtin"
    assert len(loads) == 2


def test_tenant_is_resolved_only_when_a_tenant_scoped_profile_could_apply(db, calls):
    _, tenants = calls
    _publish(db, scope={"tenant_id": "acme"}, turns=7)

    assert profile_selection.load_active_profile(task_type="chat", user_id="u").profile_id == "builtin"
    assert tenants == []
    assert profile_selection.load_active_profile(task_type="finance", user_id="u").max_react_turns == 7
    assert tenants == ["u"]
    # An explicit tenant is used as given.
    assert (
        profile_selection.load_active_profile(task_type="finance", user_id="u", tenant_id="other").profile_id
        == "builtin"
    )
    assert tenants == ["u"]


def test_callers_own_the_returned_profile(db):
    _publish(db)
    first = profile_selection.load_active_profile(task_type="finance")
    first.max_react_turns = 99
    assert profile_selection.load_active_profile(task_type="finance").max_react_turns == 12
