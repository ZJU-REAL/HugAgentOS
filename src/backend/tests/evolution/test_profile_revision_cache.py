"""Active profiles are loaded once per capability revision; profile writes move it."""

from __future__ import annotations

import pytest

from core.db import capability_revision
from core.db.models import ContentBlock
from core.db.models.evolution import EvolutionAgentProfile
from core.evolution.profiles import agent_profile, profile_selection
from tests.db_support import file_engine, session_factory, share_factory


@pytest.fixture
def db(tmp_path, monkeypatch):
    engine = file_engine(
        tmp_path / "profiles.db",
        tables=[ContentBlock.__table__, EvolutionAgentProfile.__table__],
    )
    factory = session_factory(engine)
    share_factory(monkeypatch, factory)
    monkeypatch.setattr(profile_selection, "_ACTIVE", capability_revision.RevisionMemo())
    capability_revision._expire_observed()
    loads = []
    real = profile_selection._load_active_profiles

    def counting():
        loads.append(1)
        return real()

    monkeypatch.setattr(profile_selection, "_load_active_profiles", counting)
    tenants = []
    monkeypatch.setattr(
        "core.auth.tenancy.tenant_of", lambda user_id: tenants.append(user_id) or "acme"
    )
    session = factory()
    yield session, loads, tenants
    session.close()
    capability_revision._expire_observed()
    engine.dispose()


def _row(profile_id, *, task_types, scope=None, turns=12):
    profile = agent_profile.builtin_profile()
    profile.profile_id = profile_id
    profile.task_types = list(task_types)
    profile.scope = dict(scope or {})
    profile.max_react_turns = turns
    return EvolutionAgentProfile(
        profile_id=profile_id,
        version="v1",
        task_types=list(task_types),
        scope=dict(scope or {}),
        payload=profile.to_dict(),
        is_active=True,
    )


def test_turns_reuse_parsed_profiles_until_a_profile_write(db):
    session, loads, tenants = db
    row = _row("auto-finance", task_types=["finance"])
    session.add(row)
    session.commit()

    for _ in range(5):  # five turns
        assert profile_selection.load_active_profile(task_type="finance", user_id="u").max_react_turns == 12
    assert len(loads) == 1
    # No tenant-scoped profile: the subject's tenant is never looked up.
    assert tenants == []

    row.is_active = False
    session.commit()  # the write hook moves the revision; this worker sees it at once
    assert profile_selection.load_active_profile(task_type="finance", user_id="u").profile_id == "builtin"
    assert len(loads) == 2


def test_tenant_is_resolved_only_when_a_tenant_scoped_profile_could_apply(db):
    session, _, tenants = db
    session.add(_row("acme-finance", task_types=["finance"], scope={"tenant_id": "acme"}, turns=7))
    session.commit()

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
    session, _, _ = db
    session.add(_row("auto-finance", task_types=["finance"]))
    session.commit()
    first = profile_selection.load_active_profile(task_type="finance")
    first.max_react_turns = 99
    assert profile_selection.load_active_profile(task_type="finance").max_react_turns == 12
