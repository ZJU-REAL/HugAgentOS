"""混合模式下能力中心只列云端账号同步下来的那份；插件自带的技能只在插件下露面。"""

from __future__ import annotations

import pytest
from core.capabilities.constants import KIND_PLUGIN, KIND_SKILL
from core.capabilities.reference import cloud_ref, profile_id
from core.foundation.db.engine import get_db
from core.foundation.db.models import AdminSkill
from features.desktop import plugin_resolution as desktop_plugin_resolution
from features.desktop.bridge import identity as bridge_identity
from features.desktop.capabilities import device_catalog, plugins, registry, skill_account, skill_candidates
from tests.features.desktop.capabilities._cloud_identity import CLOUD_BASE, CLOUD_USER, cloud_state, publish_local_skill


def _install(kind: str, key: str, **kwargs):
    registry.upsert(
        profile_id=profile_id(CLOUD_BASE, CLOUD_USER),
        ref=cloud_ref(CLOUD_BASE, kind, key, scope="shared"),
        display_name=key,
        **kwargs,
    )


def _catalog(client, kind: str) -> list:
    response = client.get("/v1/catalog")
    assert response.status_code == 200
    return [item["id"] for item in response.json()["data"][kind]]


def test_only_cloud_synced_capabilities_show_up(hybrid_catalog_client):
    assert _catalog(hybrid_catalog_client, "mcp") == []
    assert _catalog(hybrid_catalog_client, "skills") == []
    _install(KIND_SKILL, "officecli-docx")
    assert _catalog(hybrid_catalog_client, "skills") == ["officecli-docx"]


@pytest.mark.parametrize(
    "plugin_synced, source_plugin",
    # 技能清单和插件清单是两次同步；历史条目没有归属标记，靠插件登记的组件边兜住。
    [(False, "feishu"), (True, "")],
    ids=["before-plugin-syncs", "without-ownership-tag"],
)
def test_plugin_skill_stays_out_of_the_skill_library(hybrid_catalog_client, plugin_synced, source_plugin):
    if plugin_synced:
        _install(KIND_PLUGIN, "feishu", payload={"components": {"skills": ["feishu-doc"]}})
    _install(KIND_SKILL, "feishu-doc", source_plugin=source_plugin)
    _install(KIND_SKILL, "market-x")
    assert _catalog(hybrid_catalog_client, "skills") == ["market-x"]


def test_builtin_skills_stay_resolvable_as_dependencies(index_db, caps_root, monkeypatch):
    monkeypatch.setattr(bridge_identity, "get_state", cloud_state)
    monkeypatch.setattr("features.desktop.auth.bridge.bridge_enabled", lambda: True)
    assert [c.runtime_name for c in skill_candidates.builtin_candidates()]


def test_private_capabilities_of_this_user_survive(hybrid_catalog_client):
    session = hybrid_catalog_client.app.dependency_overrides[get_db]()
    session.add(AdminSkill(
        skill_id="my-own", display_name="我自己写的", description="private", skill_content="# mine", owner_user_id=CLOUD_USER
    ))
    session.commit()
    assert "my-own" in _catalog(hybrid_catalog_client, "skills")


@pytest.mark.parametrize(
    "hybrid, owner, visible", [(True, None, False), (True, "owner", True), (False, None, True)]
)
def test_shared_local_plugins_only_resolve_off_hybrid(
    index_db, caps_root, isolated_local_skills, monkeypatch, hybrid, owner, visible
):
    monkeypatch.setattr(device_catalog, "active", lambda: hybrid)
    monkeypatch.setattr(skill_account, "current_account_profile", lambda: profile_id(CLOUD_BASE, CLOUD_USER))
    monkeypatch.setattr(skill_account, "account_authorized_for", lambda _uid: True)
    publish_local_skill("sitebuilder")
    plugins.publish_local_plugin(
        {"slug": "sites", "name": "本机 sites", "components": {"skills": ["sitebuilder"]}}, owner_user_id=owner
    )
    plan = desktop_plugin_resolution.resolve_desktop_progressive_plugins(
        user_id="owner", enabled_skill_ids=["sitebuilder"], enabled_mcp_ids=[], plugin_ids=None
    )
    assert ("sites" in [p.slug for p in plan.deferred]) is visible
