"""Skill writers go through ``skills.store.write``.

Rows are written one by one so the store hooks see which skills to publish, and
a writer that never refreshed caches now calls ``write.changed`` after commit.
"""

from __future__ import annotations

import pytest
from core.capabilities.skills.store import hooks
from core.capabilities.skills.store import write as skill_store
from core.foundation.db.engine import Base
from core.foundation.db.models import (
    AdminSkill,
    ContentBlock,
    InstalledPlugin,
    SkillDependencyRequest,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

SKILL_MD = "---\nname: {sid}\ndescription: fixture\n---\nbody\n"


def _skill(sid: str, **values) -> AdminSkill:
    return AdminSkill(
        skill_id=sid,
        skill_content=SKILL_MD.format(sid=sid),
        display_name=sid,
        description="fixture",
        **values,
    )


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()
    engine.dispose()


@pytest.fixture
def published(monkeypatch):
    """Skill ids each commit hands to the publisher."""
    calls: list = []
    monkeypatch.setattr(
        hooks, "submit", lambda ids=None, **_: calls.append(None if ids is None else set(ids))
    )
    return calls


@pytest.fixture
def changed(monkeypatch):
    calls: list = []
    monkeypatch.setattr(skill_store, "changed", lambda deleted=(): calls.append(list(deleted)))
    return calls


@pytest.fixture
def plugin(db, monkeypatch):
    from core.capabilities.plugins.management import change_effects

    refreshed: list = []
    monkeypatch.setattr(
        change_effects,
        "refresh_after_change",
        lambda owner, deleted=(): refreshed.append((owner, list(deleted))),
    )
    monkeypatch.setattr(change_effects, "remove_plugin_from_store", lambda slug: None)
    monkeypatch.setattr(
        "core.capabilities.plugins.management.lifecycle.set_enabled", lambda *a, **k: None
    )
    db.add_all(
        [_skill("p-a", source_plugin="p"), _skill("p-b", source_plugin="p"), _skill("other")]
    )
    db.add(
        InstalledPlugin(
            install_id="inst-p",
            slug="p",
            name="P",
            component_ids={"skills": ["p-a", "p-b"], "mcp": []},
        )
    )
    db.commit()
    return refreshed


def test_plugin_uninstall_deletes_rows_one_by_one_and_drops_their_copies(db, plugin, published):
    from core.capabilities.plugins.management import lifecycle

    published.clear()
    result = lifecycle.uninstall_plugin(db, "inst-p", owner_user_id=None)

    assert result["removed_skills"] == 2
    # A bulk delete only told the hooks "something changed" (full reconcile);
    # row deletes name exactly the removed skills.
    assert published == [{"p-a", "p-b"}]
    assert sorted(plugin[0][1]) == ["p-a", "p-b"]
    assert [row.skill_id for row in db.query(AdminSkill).all()] == ["other"]


def test_plugin_toggle_publishes_exactly_its_skills(db, plugin, published):
    from core.capabilities.plugins.management import lifecycle

    published.clear()
    lifecycle.set_plugin_enabled(db, "inst-p", enabled=False, owner_user_id=None)

    assert published == [{"p-a", "p-b"}]
    db.expire_all()
    assert {r.skill_id: r.is_enabled for r in db.query(AdminSkill).all()} == {
        "p-a": False,
        "p-b": False,
        "other": True,
    }


def test_rejecting_a_dependency_request_refreshes_skills(db, changed):
    from core.capabilities.skills.deps import requests

    db.add(_skill("needs-deps", dep_status="installing"))
    db.add(SkillDependencyRequest(request_id="req-1", skill_id="needs-deps", status="pending"))
    db.commit()

    assert requests.reject_pending(db, "req-1", reason="no", rejected_by="admin") is True
    assert changed == [[]]
    assert db.get(AdminSkill, "needs-deps").dep_status == "rejected"


def test_verified_dependencies_refresh_skills_only_when_one_became_ready(db, changed):
    from core.capabilities.skills.deps import requests

    db.add_all(
        [
            _skill("ready-now", dep_status="installing"),
            _skill("still-missing", dep_status="installing"),
        ]
    )
    db.add_all(
        [
            SkillDependencyRequest(request_id="req-a", skill_id="ready-now", status="pending"),
            SkillDependencyRequest(request_id="req-b", skill_id="still-missing", status="pending"),
        ]
    )
    db.commit()

    assert requests._record_probes(db, "run-1", {"req-b": {"pip": ["x"]}}) == {
        "satisfied": 0,
        "still_pending": 1,
    }
    assert changed == []
    assert requests._record_probes(db, "run-2", {"req-a": {"pip": []}}) == {
        "satisfied": 1,
        "still_pending": 0,
    }
    assert changed == [[]]
    assert db.get(AdminSkill, "ready-now").dep_status == "ready"


def test_core_rewrite_is_published_after_commit_and_moves_the_revision(db, published):
    from core.foundation.db.revisions import capability_revision
    from core.foundation.db.upgrades.rebind_mcp_ids import rebind_mcp_ids

    db.add(_skill("bound", allowed_tools=["old_mcp", "keep"]))
    db.add(_skill("unbound", allowed_tools=["keep"]))
    db.commit()
    before = capability_revision.read_revision(db)
    published.clear()

    rebound: set = set()
    rebind_mcp_ids(db.connection(), {"old_mcp": []}, skill_ids=rebound)
    skill_store.rewritten(db, rebound)
    assert published == []  # nothing until the transaction commits
    db.commit()

    assert rebound == {"bound"}
    assert published == [{"bound"}]
    assert capability_revision.read_revision(db) != before
    assert db.get(ContentBlock, capability_revision.REVISION_KEY) is not None


def test_core_rewrite_rolled_back_publishes_nothing(db, published):
    skill_store.rewritten(db, {"bound"})
    db.rollback()
    db.commit()
    assert published == []
