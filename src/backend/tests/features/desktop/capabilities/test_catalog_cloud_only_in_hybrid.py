"""混合模式下能力中心只列云端账号同步下来的那份，本机自带的一概不留。"""

from __future__ import annotations

import pytest
from core.capabilities.constants import KIND_SKILL
from core.capabilities.reference import cloud_ref, profile_id
from core.db.engine import get_db
from core.db.models import AdminSkill
from features.desktop import plugin_resolution as desktop_plugin_resolution
from features.desktop.bridge import identity as bridge_identity
from features.desktop.capabilities import device_catalog, plugins, registry, skill_account, skill_candidates
from tests.features.desktop.capabilities._cloud_identity import CLOUD_BASE, CLOUD_USER, cloud_token, publish_local_skill, skill_md


def _catalog(client, kind: str) -> list:
    response = client.get("/v1/catalog")
    assert response.status_code == 200
    return [item["id"] for item in response.json()["data"][kind]]


def test_builtin_skills_and_connectors_are_absent_in_hybrid(hybrid_catalog_client):
    assert _catalog(hybrid_catalog_client, "mcp") == []
    assert _catalog(hybrid_catalog_client, "skills") == []


def test_cloud_synced_capabilities_are_what_shows_up(hybrid_catalog_client):
    registry.upsert(
        profile_id=profile_id(CLOUD_BASE, CLOUD_USER),
        ref=cloud_ref(CLOUD_BASE, KIND_SKILL, "officecli-docx", scope="shared"),
        display_name="OfficeCLI Word",
    )
    assert _catalog(hybrid_catalog_client, "skills") == ["officecli-docx"]


def test_builtin_skills_stay_resolvable_as_dependencies(index_db, caps_root, monkeypatch):
    monkeypatch.setattr(bridge_identity, "get_state", lambda: {"cloud_base": CLOUD_BASE, "token": cloud_token(CLOUD_USER)})
    monkeypatch.setattr("features.desktop.auth.bridge.bridge_enabled", lambda: True)
    assert [c.runtime_name for c in skill_candidates.builtin_candidates()]


def test_private_capabilities_of_this_user_survive(hybrid_catalog_client):
    session = hybrid_catalog_client.app.dependency_overrides[get_db]()
    session.add(AdminSkill(
        skill_id="my-own", display_name="我自己写的", description="private", skill_content="# mine", owner_user_id=CLOUD_USER
    ))
    session.commit()
    assert "my-own" in _catalog(hybrid_catalog_client, "skills")


@pytest.mark.parametrize("hybrid", [True, False])
def test_local_profile_plugins_only_resolve_off_hybrid(index_db, caps_root, monkeypatch, hybrid):
    monkeypatch.setattr(device_catalog, "active", lambda: hybrid)
    monkeypatch.setattr(skill_account, "current_account_profile", lambda: profile_id(CLOUD_BASE, CLOUD_USER))
    monkeypatch.setattr(skill_account, "account_authorized_for", lambda _uid: True)
    monkeypatch.setattr(skill_candidates, "builtin_candidates", lambda: [])
    publish_local_skill("sitebuilder", body=skill_md("sitebuilder", "Build a site.", description="Build sites"), owner="owner")
    plugins.publish_local_plugin(
        {"slug": "sites", "name": "本机 sites", "components": {"skills": ["sitebuilder"]}}, owner_user_id="owner"
    )
    plan = desktop_plugin_resolution.resolve_desktop_progressive_plugins(
        user_id="owner", enabled_skill_ids=["sitebuilder"], enabled_mcp_ids=[], plugin_ids=None
    )
    slugs = [p.slug for p in plan.deferred]
    assert ("sites" in slugs) is (not hybrid), (hybrid, slugs)
