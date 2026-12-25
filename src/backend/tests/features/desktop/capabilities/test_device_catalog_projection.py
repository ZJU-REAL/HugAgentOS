"""能力中心在本机后端读到的，必须就是云端同步写入、也真正生效的那份登记表。"""

from __future__ import annotations
from features.desktop.bridge import identity as bridge_identity

import json

import pytest
from features.desktop.capabilities import device_catalog, registry
from core.capabilities.constants import KIND_AGENT, KIND_PLUGIN, KIND_SKILL
from core.capabilities.reference import cloud_ref, profile_id
from tests.features.desktop.capabilities._cloud_identity import cloud_state

_CLOUD = "https://cloud.example"


@pytest.fixture
def bridged(index_db, caps_root, monkeypatch):
    """桥已激活、身份已认出的本机后端。"""
    st = cloud_state()
    monkeypatch.setattr(bridge_identity, 'get_state', lambda: st)
    monkeypatch.setattr('features.desktop.auth.bridge.bridge_enabled', lambda: True)
    return st, profile_id(_CLOUD, "u1")


def _install(profile: str, kind: str, key: str, **kwargs):
    return registry.upsert(
        profile_id=profile,
        ref=cloud_ref(_CLOUD, kind, key, scope="shared"),
        display_name=kwargs.pop("display_name", key),
        description=kwargs.pop("description", ""),
        **kwargs,
    )


def _install_feishu(profile: str, components: dict, **payload):
    payload = {"cloud_install_id": "feishu@u1", "components": components, **payload}
    return _install(profile, KIND_PLUGIN, "feishu", display_name="飞书", payload=payload)


def test_disabled_skill_is_still_listed(bridged):
    _st, profile = bridged
    _install(profile, KIND_SKILL, "market-x", display_name="Market X", initial_enabled=False)

    items = device_catalog.catalog_overlay()["skills"]

    assert [i["id"] for i in items] == ["market-x"]
    # 停用的也要出现在清单里，否则开关根本没有地方可点。
    assert items[0]["enabled"] is False
    assert items[0]["name"] == "Market X"
    assert items[0]["kind"] == "tool_bundle"

    # 归属记在技能自己身上：插件还没同步到，它的技能也不会冒到技能库里。
    _install(profile, KIND_SKILL, "feishu-doc", source_plugin="feishu")
    overlay = device_catalog.catalog_overlay()
    assert [i["id"] for i in overlay["skills"]] == ["market-x"]
    assert overlay["hidden_skills"] == {"feishu-doc"}


def test_plugin_projection_carries_its_components(bridged):
    _st, profile = bridged
    _install_feishu(profile, {"skills": ["feishu-doc"], "mcp": ["feishu-mcp"]}, category="office")

    entries = device_catalog.plugin_entries()

    assert len(entries) == 1
    # 插件下方的技能来自登记的组件边——这里空了，界面上插件就是个空壳。
    assert entries[0]["skills"] == ["feishu-doc"]
    assert entries[0]["mcp"] == ["feishu-mcp"]
    assert entries[0]["install_id"] == "feishu@u1"
    assert entries[0]["category"] == "office"
    # 插件的技能 / 连接器只在插件下露面，不再单独进技能库和连接器库。
    overlay = device_catalog.catalog_overlay()
    assert overlay["hidden_skills"] == {"feishu-doc"}
    assert overlay["hidden_mcp"] == {"feishu-mcp"}


def test_plugin_toggle_accepts_cloud_install_id_or_slug(bridged):
    _st, profile = bridged
    inst = _install(profile, KIND_PLUGIN, "feishu", payload={"cloud_install_id": "feishu@u1"})

    assert device_catalog.set_plugin_enabled("feishu@u1", False) is True
    assert registry.get(inst.install_id).enabled is False
    assert device_catalog.set_plugin_enabled("feishu", True) is True
    assert registry.get(inst.install_id).enabled is True


def test_plugin_detail_lists_its_component_skills(bridged):
    """插件详情页里的技能来自登记表；查不到就是用户看到的「插件下方什么都没有」。"""
    _st, profile = bridged
    _install_feishu(profile, {"skills": ["feishu-doc"]})
    _install(profile, KIND_SKILL, "feishu-doc", display_name="飞书文档")

    detail = device_catalog.plugin_detail("feishu@u1")

    assert detail is not None
    assert [s["skill_id"] for s in detail["skills"]] == ["feishu-doc"]
    assert detail["skills"][0]["name"] == "飞书文档"


def test_projected_agent_accepts_only_enablement(bridged):
    _st, profile = bridged
    inst = _install(profile, KIND_AGENT, "analyst", display_name="分析师", initial_enabled=True)

    assert [(e["agent_id"], e["name"]) for e in device_catalog.agent_entries()] == [("analyst", "分析师")]
    assert device_catalog.toggle_projected_agent("analyst", {"name": "改名"}) is None
    updated = device_catalog.toggle_projected_agent("analyst", {"is_enabled": False})

    assert updated is not None and updated["is_enabled"] is False
    assert registry.get(inst.install_id).enabled is False
    assert device_catalog.agent_entries()[0]["is_enabled"] is False
    assert device_catalog.toggle_projected_agent("local-agent", {"is_enabled": False}) is None


def test_connectors_project_one_item_each_with_icon_and_ownership(bridged, monkeypatch):
    def connector(server_id, name, **fields):
        return {"server_id": server_id, "display_name": name, "description": "", "enabled": True,
                "source_plugin": "", "icon": "", "tools": [], **fields}

    monkeypatch.setattr(
        device_catalog,
        "_managed_connectors",
        lambda: [
            connector("db_ds1", "数据库：销售库", icon="/home/mcp/database.svg"),
            connector("db_ds2", "数据库：日志", enabled=False),
            connector("feishu-mcp", "飞书", source_plugin="feishu"),
        ],
    )

    overlay = device_catalog.catalog_overlay()
    by_id = {item["id"]: item for item in overlay["mcp"]}

    assert set(by_id) == {"db_ds1", "db_ds2"} and overlay["hidden_mcp"] == {"feishu-mcp"}
    assert by_id["db_ds1"]["name"] == "数据库：销售库"
    assert by_id["db_ds1"]["icon"] == "/home/mcp/database.svg"
    assert by_id["db_ds2"]["enabled"] is False
    # 没有图标就不要塞一个空串进去——前端据此回落到默认图标。
    assert "icon" not in by_id["db_ds2"]


def _install_plugin_with_ui(profile: str, slug: str, ui: dict, *, enabled: bool = True):
    """云端同步下来的插件：登记表一条 + 存储里的 plugin.json（带界面贡献）。"""
    from features.desktop.capabilities import store
    from features.desktop.capabilities.paths import revision_for_hash

    manifest = {"slug": slug, "name": slug, "ui_contributions": ui}
    files = {"plugin.json": json.dumps(manifest, ensure_ascii=False)}
    revision = revision_for_hash("a" * 64)
    store.write_from_files(KIND_PLUGIN, profile, slug, revision, files)
    inst = _install(
        profile, KIND_PLUGIN, slug, payload={"cloud_install_id": f"{slug}@u1"}, enabled=enabled
    )
    registry.set_state(inst.install_id, "ready", resolved_revision=revision)
    return inst


def test_cloud_plugin_ui_contributions_follow_the_device_enable_switch(bridged):
    """界面贡献和启停同源：本机关掉插件，它贡献的面板必须立刻不再下发。"""
    _, profile = bridged
    ui = {"contributes": {"modules": [{"id": "sites-panel", "title": {"zh-CN": "站点"}}]}}
    inst = _install_plugin_with_ui(profile, "sites", ui)

    items = device_catalog.plugin_ui_contributions()
    assert [item["slug"] for item in items] == ["sites"]
    assert items[0]["contributes"]["modules"][0]["id"] == "sites-panel"

    registry.set_enabled(inst.install_id, False)
    assert device_catalog.plugin_ui_contributions() == []


def test_installed_list_merges_local_and_cloud_copies_by_slug():
    """两边的 install_id 天生对不上；用它做键会让同一个插件并排出现两张卡。"""
    local = [{"install_id": "sites@global", "slug": "sites", "name": "站点", "enabled": True}]
    cloud = [
        {"install_id": "sites@user_9543", "slug": "sites", "name": "站点·对话建站", "enabled": False}
    ]

    merged = device_catalog.merge_items(local, cloud, key="slug")

    assert len(merged) == 1
    assert merged[0]["install_id"] == "sites@user_9543"
    assert merged[0]["name"] == "站点·对话建站"
    assert merged[0]["enabled"] is False
