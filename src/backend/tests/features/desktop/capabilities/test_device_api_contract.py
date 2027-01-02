"""本机能力接口只读：来源清单与 mcp.json 投影都不能越账号，同步也要认账号。"""
from features.desktop.bridge import client as bridge_client
from features.desktop.bridge import identity as bridge_identity
from features.desktop.capabilities import skill_account

from types import SimpleNamespace
import pytest
from features.desktop.capabilities import registry, store
from core.capabilities.reference import cloud_ref
from tests.features.desktop.capabilities._cloud_identity import publish_local_skill
from tests.features.desktop.capabilities.test_desktop_capabilities_api import cloud as cloud
from tests.features.desktop.capabilities.test_desktop_capabilities_api import client, USER, PROFILE


def install(kind, key):
    item = registry.upsert(
        profile_id=PROFILE,
        ref=cloud_ref("https://cloud.example", kind, key, scope="shared"),
        content_hash="a" * 64,
        source="cloud",
    )
    entry = {"skill": "SKILL.md", "agent": "agent.json", "plugin": "plugin.json"}[kind]
    store.write_from_files(kind, PROFILE, key, "a" * 12, {entry: "{}"})
    registry.set_state(item.install_id, "ready", resolved_revision="a" * 12)


def test_disabled_cloud_mcp_remains_visible_and_cannot_win(client, monkeypatch):
    from features.desktop.capabilities import mcp_json
    from core.capabilities.mcp.configured_servers import McpServerConfigService

    manifest = {
        "revision": "r1",
        "servers": [{"server_id": "remote", "component": "remote", "tools": [{"name": "run"}]}],
    }
    monkeypatch.setattr(bridge_client, 'get_cached_manifest', lambda: manifest)
    monkeypatch.setattr(mcp_json, "managed_enabled", lambda profile: {"remote": False})
    monkeypatch.setattr(
        McpServerConfigService,
        "get_instance",
        lambda: SimpleNamespace(
            get_all_servers=lambda **kw: {}, get_owned_servers=lambda *a, **kw: {}
        ),
    )
    response = client.get("/v1/desktop/capabilities/installations?kind=mcp")
    assert response.status_code == 200
    remote = next(i for i in response.json()["data"]["items"] if i["server_id"] == "remote")
    assert remote["enabled"] is False and remote["usable"] is False
    assert remote["resolution"]["outcome"] == "unusable"


@pytest.mark.parametrize("kind", ["skill", "agent", "plugin", "mcp"])
async def test_management_lists_cannot_expose_another_bridged_account(client, monkeypatch, kind):
    from core.capabilities.mcp.configured_servers import McpServerConfigService
    from core.capabilities.agents.edition import UserAgentService

    if kind != "mcp":
        install(kind, key="private-account-b")
    monkeypatch.setattr(skill_account, 'current_local_user_id', lambda: "local-account-b")
    monkeypatch.setattr(
        McpServerConfigService,
        "get_instance",
        lambda: SimpleNamespace(
            get_all_servers=lambda **kw: {}, get_owned_servers=lambda *args, **kw: {}
        ),
    )
    monkeypatch.setattr(
        UserAgentService,
        "__init__",
        lambda self, db: setattr(self, "repo", SimpleNamespace(list_for_user=lambda uid: [])),
    )
    monkeypatch.setattr(
        bridge_client,
        'get_cached_manifest',
        lambda: {
            "servers": [{"server_id": "private-account-b", "tools": [{"name": "private-tool"}]}]
        },
    )
    response = client.get("/v1/desktop/capabilities/installations", params={"kind": kind})
    assert response.status_code == 200
    assert response.json()["data"]["profile_id"] is None
    assert "private-account-b" not in response.text


def test_mcp_document_and_sync_cannot_target_another_bridged_account(client, monkeypatch):
    from features.desktop.capabilities import mcp_json

    monkeypatch.setattr(skill_account, 'current_local_user_id', lambda: "local-account-b")
    monkeypatch.setattr(
        mcp_json,
        "load",
        lambda: SimpleNamespace(
            generation=1,
            digest="digest",
            local={},
            managed={PROFILE: {"servers": {"private-account-b": {}}}},
        ),
    )
    response = client.get("/v1/desktop/capabilities/mcp-json")
    assert response.status_code == 200 and response.json()["data"]["managedProfiles"] == {}
    assert response.json()["data"]["digest"] == "digest"
    response = client.post("/v1/desktop/capabilities/sync")
    assert response.status_code == 403


def test_local_skill_stays_listed_without_a_live_cloud_account(client, monkeypatch):
    """云端断线不影响本机技能：它不属于任何云端账号，照样列出且可用。"""
    publish_local_skill("offline-local", owner=USER)
    monkeypatch.setattr(bridge_identity, 'get_state', lambda: None)
    response = client.get("/v1/desktop/capabilities/installations", params={"kind": "skill"})
    assert response.status_code == 200
    item = next(
        i
        for i in response.json()["data"]["items"]
        if i["install_id"] == "skill:local:offline-local"
    )
    assert item["state"] == "ready" and item["usable"] and item["source"] == "local"
