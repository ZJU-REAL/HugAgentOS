"""本机能力接口：登录同步即全部就绪、只读的来源清单、视图重建。"""

from __future__ import annotations

import copy
import threading
import time

import pytest

from core.capabilities.constants import KIND_SKILL
from core.capabilities.manifest_protocol import (
    build_entity_manifest,
    build_manifest,
    build_skill_manifest,
    canonical_hash,
)
from core.capabilities.reference import profile_id
from core.capabilities.skills import config as skill_config
from core.infra import directory_links as junction
from features.desktop.api.desktop_capabilities import router
from features.desktop.bridge import identity as bridge_identity, managed_connectors as bridge_managed_connectors
from features.desktop.capabilities import registry, skill_account, skill_paths, store
from features.desktop.capability import sync_check
from tests.features.desktop.capabilities._cloud_identity import CLOUD_BASE, FakeCloud, FakeCloud as _Cloud, cloud_token, skill_md  # noqa: F401
from tests.http_support import make_api_client, make_user

USER = "local-u1"
STATE = {"cloud_base": CLOUD_BASE, "token": cloud_token("u-1"), "expires_at": 0}
PROFILE = profile_id(STATE["cloud_base"], "u-1")
CHECK = "/v1/desktop/capabilities/sync-check"
SYNC = "/v1/desktop/capabilities/sync"


def _md(sid: str, body: str = "x") -> str:
    return skill_md(sid, body) + "\n"


@pytest.fixture
def cloud():
    return FakeCloud({"ppt-design": {"SKILL.md": _md("ppt-design", "cloud")}, "market-x": {"a.py": "1"}})


@pytest.fixture
def client(tmp_path, monkeypatch, index_db, cloud):
    monkeypatch.setattr("features.desktop.capability.sync_check.CHECK_INTERVAL_SECONDS", 0)
    monkeypatch.setenv("SANDBOX_SKILLS_DIR", str(tmp_path / "ws" / "skills"))
    monkeypatch.setenv("HUGAGENT_CAPS_ROOT", str(tmp_path / "caps"))
    monkeypatch.setenv("HUGAGENT_DESKTOP_BRIDGE_SECRET", "s")
    builtin = tmp_path / "builtin"
    (builtin / "ppt-design").mkdir(parents=True)
    (builtin / "ppt-design" / "SKILL.md").write_text(_md("ppt-design", "old"))
    monkeypatch.setattr(skill_config, "_builtin_skills_dir", lambda: builtin)
    monkeypatch.setattr(skill_paths, "builtin_dir", lambda: builtin)
    bridge_identity.reset_for_tests()
    monkeypatch.setattr("features.desktop.auth.bridge.bridge_enabled", lambda: True)
    monkeypatch.setattr(skill_account, "current_local_user_id", lambda: USER)
    monkeypatch.setattr(bridge_identity, "get_state", lambda: dict(STATE, expires_at=time.time() + 60))
    monkeypatch.setattr("core.capabilities.skills.cache_refresh.refresh_skill_caches", lambda: None)
    monkeypatch.setattr("features.desktop.bridge.cloud_http.get", cloud.get)

    yield make_api_client(router, user=make_user(USER, "t", user_center_id="c1"))
    bridge_identity.reset_for_tests()


def _iid(sid: str) -> str:
    return registry.install_id(KIND_SKILL, PROFILE, sid)


def test_sync_prepares_everything(client):
    """登录后的这一次同步就把云端技能全部准备好——没有「待下载」这个中间态。"""
    r = client.post(SYNC)
    assert r.status_code == 200
    status = r.json()["data"]
    assert status["pending_count"] == 0 and status["installed_count"] == 2

    items = {i["install_id"]: i for i in client.get("/v1/desktop/capabilities/installations").json()["data"]["items"]}
    assert items[_iid("market-x")]["state"] == "ready"
    assert items[_iid("ppt-design")]["resolution"] == {"outcome": "chosen", "reason": "account_unique"}
    assert items["skill:builtin:ppt-design"]["resolution"]["outcome"] == "shadowed"

    view = skill_config.get_user_skills_dir(USER)
    assert junction.is_directory_link(view / "market-x")
    assert "cloud" in (view / "ppt-design" / "SKILL.md").read_text()


def test_sync_is_idempotent(client):
    """重复同步不重复下载，也不改变结果。"""
    first = client.post(SYNC).json()["data"]
    revisions = store.revisions(KIND_SKILL, PROFILE, "ppt-design")
    second = client.post(SYNC).json()["data"]
    assert second["installed_count"] == first["installed_count"] == 2
    assert store.revisions(KIND_SKILL, PROFILE, "ppt-design") == revisions


def test_rebuild_views(client):
    client.post(SYNC)
    r = client.post("/v1/desktop/capabilities/views/rebuild")
    assert r.status_code == 200 and "user" in r.json()["data"]


def test_manual_management_endpoints_are_gone(client):
    """手动准备 / 移除 / 同名选择 / 本机副本这些入口已经整体下线。"""
    assert client.post(
        "/v1/desktop/capabilities/preparations", json={"install_ids": [_iid("market-x")]}
    ).status_code == 404
    assert client.post(
        "/v1/desktop/capabilities/removals",
        json={"install_id": _iid("ppt-design"), "target": "device"},
    ).status_code == 404
    assert client.put(
        "/v1/desktop/capabilities/name-preferences",
        json={"runtime_name": "ppt-design", "install_id": "skill:builtin:ppt-design"},
    ).status_code == 404
    assert client.post(
        f"/v1/desktop/capabilities/installations/{_iid('ppt-design')}/local-copy", json={}
    ).status_code == 404


def test_endpoints_refuse_outside_desktop_store(client, monkeypatch):
    monkeypatch.delenv("HUGAGENT_CAPS_ROOT")
    assert client.get("/v1/desktop/capabilities/installations").status_code == 403


def test_sync_check_compares_the_current_account_without_installing(client):
    assert client.get(CHECK).json()["data"]["changed"] is None
    assert client.post(SYNC).status_code == 200
    before = client.get("/v1/desktop/capabilities/installations").json()["data"]
    response = client.get(CHECK)
    assert response.status_code == 200
    assert response.json()["data"]["changed"] is False
    assert client.get("/v1/desktop/capabilities/installations").json()["data"] == before


def test_content_edit_with_unchanged_count_is_detected_then_cleared(client, cloud):
    assert client.post(SYNC).status_code == 200
    baseline = client.get("/v1/desktop/capabilities/installations").json()
    newer = FakeCloud({"ppt-design": {"SKILL.md": _md("ppt-design", "edited")}, "market-x": {"a.py": "1"}})
    cloud.manifest, cloud.bundles = newer.manifest, newer.bundles
    cloud.requests.clear()
    assert client.get(CHECK).json()["data"]["changed"] is True
    assert all(url.endswith("/manifest") for url in cloud.requests), "checks never download bundles"
    assert client.get("/v1/desktop/capabilities/installations").json()["data"] == baseline["data"]
    assert client.post(SYNC).status_code == 200
    assert client.get(CHECK).json()["data"]["changed"] is False


@pytest.mark.parametrize("kind", ["skill", "mcp", "agent", "plugin"])
def test_each_account_manifest_change_is_detected(client, cloud, kind):
    assert client.post(SYNC).status_code == 200
    if kind == "skill":
        cloud.manifest = build_skill_manifest([])
    elif kind == "mcp":
        cloud.connectors = build_manifest(
            [{"server_id": "new", "tools": [], "schema_hash": canonical_hash([])}]
        )
    elif kind == "agent":
        cloud.entities[kind] = build_entity_manifest(
            kind,
            [
                {
                    "agent_id": "new", "name": "New", "description": "", "version": "1",
                    "content_hash": "a" * 64, "is_enabled": True,
                }
            ],
        )
    else:
        cloud.entities[kind] = build_entity_manifest(
            kind,
            [
                {
                    "install_id": "new", "slug": "new", "name": "New", "description": "",
                    "version": "1", "category": "", "content_hash": "b" * 64, "enabled": True,
                    "skills": [], "mcp": [],
                }
            ],
        )
    assert client.get(CHECK).json()["data"]["changed"] is True
    if kind == "mcp":
        assert client.post(SYNC).status_code == 200
        assert client.get(CHECK).json()["data"]["changed"] is False
        assert any(s["server_id"] == "new" for s in bridge_managed_connectors.managed_connectors())


def test_toggles_and_order_alone_are_not_updates(client, cloud):
    assert client.post(SYNC).status_code == 200
    entries = copy.deepcopy(cloud.manifest["skills"])
    for entry in entries:
        entry["enabled"] = not entry["enabled"]
    cloud.manifest = build_skill_manifest(list(reversed(entries)))
    assert client.get(CHECK).json()["data"]["changed"] is False


def test_network_or_invalid_manifest_is_unknown(client, cloud, monkeypatch):
    assert client.post(SYNC).status_code == 200
    original = cloud.get

    def offline(*args, **kwargs):
        raise RuntimeError("sensitive upstream detail")

    monkeypatch.setattr("features.desktop.bridge.cloud_http.get", offline)
    response = client.get(CHECK)
    assert response.json()["data"]["changed"] is None
    assert "sensitive" not in response.text
    monkeypatch.setattr("features.desktop.bridge.cloud_http.get", original)
    cloud.manifest = {"version": 99}
    assert client.get(CHECK).json()["data"]["changed"] is None


def test_check_cache_is_shared_but_invalidated_by_new_local_snapshot(client, cloud, monkeypatch):
    assert client.post(SYNC).status_code == 200
    cloud.manifest = build_skill_manifest([])
    monkeypatch.setattr("features.desktop.capability.sync_check.CHECK_INTERVAL_SECONDS", 60)
    assert client.get(CHECK).json()["data"]["changed"] is True
    cloud.requests.clear()
    assert client.get(CHECK).json()["data"]["changed"] is True
    assert cloud.requests == []
    assert client.post(SYNC).status_code == 200
    assert client.get(CHECK).json()["data"]["changed"] is False


def test_check_rejects_an_account_switch_during_request(client, cloud, monkeypatch):
    assert client.post(SYNC).status_code == 200
    original = cloud.get

    def switched(*args, **kwargs):
        result = original(*args, **kwargs)
        monkeypatch.setattr(bridge_identity, "get_state", lambda: {**STATE, "token": cloud_token("u-2")})
        return result

    monkeypatch.setattr("features.desktop.bridge.cloud_http.get", switched)
    response = client.get(CHECK)
    assert response.status_code == 409
    assert "changed" not in response.json().get("data", {})


def _check_requests(cloud):
    return [(url, headers) for url, headers in zip(cloud.requests, cloud.headers) if url.endswith("manifest")]


def test_unchanged_account_is_confirmed_by_304s_without_copies_or_hashes(client, cloud, monkeypatch):
    assert client.post(SYNC).status_code == 200
    cloud.honor_etag = True
    cloud.requests.clear()
    cloud.headers.clear()

    def must_not_run(*_a, **_k):
        raise AssertionError("matching revisions need no manifest copy or content hash")

    monkeypatch.setattr(sync_check, "_content", must_not_run)
    monkeypatch.setattr(sync_check, "_snapshot", must_not_run)
    assert client.get(CHECK).json()["data"]["changed"] is False
    sent = _check_requests(cloud)
    assert len(sent) == 4
    assert all("Cache-Control" not in headers and headers["If-None-Match"] for _url, headers in sent)


def test_real_change_is_still_detected_with_revalidation(client, cloud):
    assert client.post(SYNC).status_code == 200
    cloud.honor_etag = True
    newer = FakeCloud({"ppt-design": {"SKILL.md": _md("ppt-design", "edited")}, "market-x": {"a.py": "1"}})
    cloud.manifest = newer.manifest
    assert client.get(CHECK).json()["data"]["changed"] is True


def test_toggle_only_difference_is_hashed_once_then_revalidated(client, cloud, monkeypatch):
    assert client.post(SYNC).status_code == 200
    cloud.honor_etag = True
    entries = copy.deepcopy(cloud.manifest["skills"])
    for entry in entries:
        entry["enabled"] = not entry["enabled"]
    cloud.manifest = build_skill_manifest(entries)
    assert client.get(CHECK).json()["data"]["changed"] is False
    # The next check revalidates against the equivalent cloud revision: 304, no hashing.
    content = sync_check._content
    monkeypatch.setattr(sync_check, "_content", lambda *_a: (_ for _ in ()).throw(AssertionError("hashed")))
    assert client.get(CHECK).json()["data"]["changed"] is False
    # ...and a real edit after the toggle is still an update.
    monkeypatch.setattr(sync_check, "_content", content)
    entries[0]["content_hash"] = "f" * 64
    cloud.manifest = build_skill_manifest(entries)
    assert client.get(CHECK).json()["data"]["changed"] is True


def test_manifests_are_fetched_in_parallel_without_the_check_lock(client, cloud, monkeypatch):
    assert client.post(SYNC).status_code == 200
    cloud.honor_etag = True
    original = cloud.get
    gate = threading.Barrier(4, timeout=5)
    seen = []

    def concurrent(url, headers=None, timeout=None):
        seen.append(sync_check._lock.locked())
        gate.wait()  # only passes when all four requests are in flight together
        return original(url, headers=headers, timeout=timeout)

    monkeypatch.setattr("features.desktop.bridge.cloud_http.get", concurrent)
    assert client.get(CHECK).json()["data"]["changed"] is False
    assert seen == [False] * 4
