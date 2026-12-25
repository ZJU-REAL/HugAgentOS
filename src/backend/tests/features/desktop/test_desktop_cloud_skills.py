"""桌面双端技能：清单 → 安装意图 → 同一轮下载发布 → 存储层 revision → 运行视图联接。"""

from __future__ import annotations

import json
import time

import pytest

from core.capabilities.constants import KIND_SKILL
from core.capabilities.manifest_protocol import CapabilityManifestError, skill_content_hash, token_subject, validate_skill_manifest
from core.capabilities.reference import profile_id
from core.capabilities.skills import config as skill_config
from core.capabilities.skills.loader import MultiSourceSkillLoader
from core.infra import directory_links as junction
from features.desktop.bridge import gateway as bridge_gateway
from features.desktop.bridge import identity as bridge_identity
from features.desktop.bridge import skills as cloud_skills
from features.desktop.capabilities import registry, skill_account, skill_paths, skills, store
from tests.features.desktop.capabilities._cloud_identity import FakeCloud, cloud_token, skill_md as _skill_md, zip_files
from tests.features.desktop.index_fixtures import _capability_index  # noqa: F401


def _token(user_id: str) -> str:
    return cloud_token(user_id, center="center-" + user_id, session="session-" + user_id)


def test_skill_manifest_roundtrip_and_strictness():
    manifest = FakeCloud({"a": {"scripts/run.py": "print(1)"}}).manifest
    assert validate_skill_manifest(json.loads(json.dumps(manifest))) == manifest

    bad = json.loads(json.dumps(manifest))
    bad["skills"][0]["description"] = "tampered"
    with pytest.raises(CapabilityManifestError):
        validate_skill_manifest(bad)
    with pytest.raises(CapabilityManifestError):
        validate_skill_manifest({**manifest, "version": 99})
    incomplete = json.loads(json.dumps(manifest))
    del incomplete["skills"][0]["content_hash"]
    with pytest.raises(CapabilityManifestError):
        validate_skill_manifest(incomplete)


def test_skill_content_hash_is_order_independent():
    a = skill_content_hash("x", {"b": "2", "a": "1"})
    assert a == skill_content_hash("x", {"a": "1", "b": "2"}) != skill_content_hash("y", {"a": "1", "b": "2"})


def test_token_subject_and_state_fingerprint_survive_rotation():
    assert token_subject(_token("u-1")) == "u-1"
    assert token_subject("opaque") == ""
    same_user = [
        {"cloud_base": "https://c", "token": _token("u-1")},
        {"cloud_base": "https://c", "token": _token("u-1")},
    ]
    assert bridge_identity.state_fingerprint(same_user[0]) == bridge_identity.state_fingerprint(same_user[1])
    other = {"cloud_base": "https://c", "token": _token("u-2")}
    assert bridge_identity.state_fingerprint(same_user[0]) != bridge_identity.state_fingerprint(other)


_STATE = {"cloud_base": "https://cloud.example", "token": _token("u-1"), "expires_at": 0}
_PROFILE = profile_id(_STATE["cloud_base"], "u-1")


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("SANDBOX_SKILLS_DIR", str(tmp_path / "workspace" / "skills"))
    monkeypatch.setenv("HUGAGENT_CAPS_ROOT", str(tmp_path / "caps"))
    monkeypatch.setenv("HUGAGENT_DESKTOP_BRIDGE_SECRET", "test-secret")
    builtin = tmp_path / "builtin"
    (builtin / "ppt-design").mkdir(parents=True)
    (builtin / "ppt-design" / "SKILL.md").write_text(_skill_md("ppt-design", "old"))
    monkeypatch.setattr(skill_config, "_builtin_skills_dir", lambda: builtin)
    monkeypatch.setattr(skill_paths, "builtin_dir", lambda: builtin)
    bridge_identity.reset_for_tests()
    monkeypatch.setattr("features.desktop.auth.bridge.bridge_enabled", lambda: True)
    monkeypatch.setattr(bridge_identity, "get_state", lambda: dict(_STATE, expires_at=time.time() + 60))
    monkeypatch.setattr(skill_account, "current_local_user_id", lambda: "u")
    monkeypatch.setattr("core.capabilities.skills.cache_refresh.refresh_skill_caches", lambda: None)
    yield tmp_path
    bridge_identity.reset_for_tests()


def _cloud(monkeypatch, skills_: dict, disabled=()):
    """``disabled`` 里的技能仍在清单里，只是云端当前停用——清单下发的是全集。"""
    fake = FakeCloud(skills_, disabled=disabled)
    fake.honor_etag = True
    monkeypatch.setattr("features.desktop.bridge.cloud_http.get", fake.get)
    return fake


def _iid(sid: str) -> str:
    return registry.install_id(KIND_SKILL, _PROFILE, sid)


def _downloaded_ids(fake) -> list:
    return sorted(u.rsplit("/", 2)[1] for u in fake.requests if u.endswith("/bundle"))


def test_sync_downloads_everything_in_the_manifest(dirs, monkeypatch):
    """登录时的这一次同步就把清单里的技能全部下载好，没有「待下载」这个中间态。"""
    fake = _cloud(monkeypatch, {"market-x": {"scripts/a.py": "print()"}, "ppt-design": {}})
    cloud_skills.sync_blocking(_STATE)

    assert _downloaded_ids(fake) == ["market-x", "ppt-design"]
    rows = {i.key: i for i in registry.list_installations(kind=KIND_SKILL, profile_id=_PROFILE)}
    assert set(rows) == {"market-x", "ppt-design"} and all(r.state == "ready" for r in rows.values())
    st = cloud_skills.status()
    assert st["pending_count"] == 0 and st["installed_count"] == 2 and st["profile_id"] == _PROFILE
    # 第二轮：manifest 未变 → 304，且不重复下载
    before = len(fake.requests)
    cloud_skills.sync_blocking(_STATE)
    assert fake.headers[before]["If-None-Match"] == f'"{fake.manifest["revision"]}"'
    assert _downloaded_ids(fake) == ["market-x", "ppt-design"]


def test_prepare_publishes_revision_and_links_view(dirs, monkeypatch):
    monkeypatch.setattr(skill_account, 'current_local_user_id', lambda: "local-user")
    fake = _cloud(monkeypatch, {"market-x": {"scripts/a.py": "print()"}})
    cloud_skills.sync_blocking(_STATE)
    results = cloud_skills.prepare(_STATE, [_iid("market-x")])
    assert results[0]["ok"] and results[0]["installation"]["state"] == "ready"
    inst = registry.get(_iid("market-x"))
    comp = store.get(KIND_SKILL, _PROFILE, "market-x", inst.resolved_revision)
    assert (comp.path / "scripts" / "a.py").read_text() == "print()"

    view = skill_config.sync_user_skill_view("local-user")
    link = view / "market-x"
    assert junction.is_directory_link(link)
    assert junction.read_directory_link(link) == comp.path.resolve()
    assert (link / "SKILL.md").read_text().startswith("---")
    # 共享目录（设备视图）不含账号私有安装，且没有任何真实拷贝
    shared = skill_config.get_sandbox_skills_dir()
    assert not (shared / "market-x").exists()
    assert junction.is_directory_link(shared / "ppt-design")
    assert _downloaded_ids(fake) == ["market-x"]


def test_prepare_rejects_tampered_bundle(dirs, monkeypatch):
    fake = _cloud(monkeypatch, {"market-x": {"SKILL.md": _skill_md("market-x", "real")}})
    fake.bundles["market-x"] = zip_files({"SKILL.md": _skill_md("market-x", "evil")}, prefix="market-x")
    cloud_skills.sync_blocking(_STATE)
    inst = registry.get(_iid("market-x"))
    assert inst.state == "failed" and store.revisions(KIND_SKILL, _PROFILE, "market-x") == []


def test_cloud_copy_wins_over_builtin_and_builtin_returns_when_removed(dirs, monkeypatch):
    _cloud(monkeypatch, {"ppt-design": {"SKILL.md": _skill_md("ppt-design", "cloud")}})
    cloud_skills.sync_blocking(_STATE)
    view = skill_config.sync_user_skill_view("u")
    assert "cloud" in (view / "ppt-design" / "SKILL.md").read_text()
    res = skills.last_resolution("u")
    assert res.reasons["ppt-design"] == "account_unique"
    assert [c.profile for c in res.shadowed["ppt-design"]] == ["builtin"]

    _cloud(monkeypatch, {})
    cloud_skills.sync_blocking(_STATE)
    assert registry.list_installations(kind=KIND_SKILL, profile_id=_PROFILE) == []
    assert len(store.revisions(KIND_SKILL, _PROFILE, "ppt-design")) == 1
    assert "cloud" in store.revisions(KIND_SKILL, _PROFILE, "ppt-design")[0].entry_file.read_text()
    view = skill_config.sync_user_skill_view("u")
    assert "old" in (view / "ppt-design" / "SKILL.md").read_text()


def test_loader_serves_the_resolved_source_and_follows_the_preference(dirs, monkeypatch):
    def load():
        sources = [s for s in skill_config.get_default_skill_sources() if s.name != "admin"]
        monkeypatch.setattr("core.capabilities.skills.loader.get_enabled_skill_sources", lambda: sources)
        loader = MultiSourceSkillLoader()
        return loader, loader.load_all_metadata()

    assert load()[1]["ppt-design"].skill_path.startswith("built-in:")
    _cloud(monkeypatch, {"ppt-design": {"SKILL.md": _skill_md("ppt-design", "from cloud")}, "market-x": {}})
    cloud_skills.sync_blocking(_STATE)
    loader, meta = load()
    assert set(meta) == {"ppt-design", "market-x"}
    assert meta["ppt-design"].skill_path.startswith("cloud:")
    assert "from cloud" in loader.load_skill_full("ppt-design").instructions
    assert loader.get_skill_source("market-x") == "cloud"
    registry.set_preference(KIND_SKILL, "ppt-design", "skill:builtin:ppt-design", chosen_by="u")
    assert load()[1]["ppt-design"].skill_path.startswith("built-in:")


def test_ready_skill_auto_updates_on_new_cloud_content(dirs, monkeypatch):
    _cloud(monkeypatch, {"market-x": {"SKILL.md": _skill_md("market-x", "v1")}})
    cloud_skills.sync_blocking(_STATE)
    r1 = registry.get(_iid("market-x")).resolved_revision

    fake = _cloud(monkeypatch, {"market-x": {"SKILL.md": _skill_md("market-x", "v2")}})
    cloud_skills.sync_blocking(_STATE)
    inst = registry.get(_iid("market-x"))
    assert inst.state == "ready" and inst.resolved_revision != r1
    assert _downloaded_ids(fake) == ["market-x"]
    assert {c.revision for c in store.revisions(KIND_SKILL, _PROFILE, "market-x")} == {r1, inst.resolved_revision}
    assert "v1" in store.get(KIND_SKILL, _PROFILE, "market-x", r1).entry_file.read_text()
    view = skill_config.sync_user_skill_view("u")
    assert "v2" in (view / "market-x" / "SKILL.md").read_text()


def test_apply_to_enabled_skill_ids_follows_cloud(dirs, monkeypatch):
    _cloud(
        monkeypatch,
        {"ppt-design": {}, "market-x": {}, "word-editing": {}},
        disabled=["word-editing"],
    )
    cloud_skills.sync_blocking(_STATE)
    # 同步即就绪：账号里的技能同一轮全部装好，停用的装了但不进本轮启用集
    out = bridge_gateway.apply_to_enabled_skill_ids(["word-editing", "ppt-design", "local-only"])
    assert out == ["ppt-design", "local-only", "market-x"]
    # 云端关着的技能也要装到本机：插件的子技能、智能体依赖的技能常常就是关着的。
    off = registry.get(_iid("word-editing"))
    assert off.state == "ready" and off.enabled is False
    assert bridge_gateway.apply_to_enabled_skill_ids(list(out)) == out
    assert bridge_gateway.apply_to_enabled_skill_ids(None) is None


def test_device_toggle_is_not_overwritten_by_a_later_sync(dirs, monkeypatch):
    """启停归本机：在本机开/关过之后，再同步一次云端清单不会把它翻回去。"""
    _cloud(monkeypatch, {"market-x": {}, "ppt-design": {}}, disabled=["market-x"])
    cloud_skills.sync_blocking(_STATE)
    registry.set_enabled(_iid("market-x"), True)
    registry.set_enabled(_iid("ppt-design"), False)

    _cloud(monkeypatch, {"market-x": {}, "ppt-design": {}}, disabled=["market-x"])
    cloud_skills.sync_blocking(_STATE)

    assert registry.get(_iid("market-x")).enabled is True
    assert registry.get(_iid("ppt-design")).enabled is False


def test_account_switch_keeps_files_isolated_per_profile(dirs, monkeypatch):
    _cloud(monkeypatch, {"my-private": {"secrets.json": "{}"}})
    cloud_skills.sync_blocking(_STATE)
    cloud_skills.prepare(_STATE, [_iid("my-private")])
    assert store.revisions(KIND_SKILL, _PROFILE, "my-private")

    other = dict(_STATE, token=_token("u-2"))
    monkeypatch.setattr(bridge_identity, 'get_state', lambda: dict(other, expires_at=time.time() + 60))
    cloud_skills.on_account_switch()
    _cloud(monkeypatch, {})
    cloud_skills.sync_blocking(other)
    view = skill_config.sync_user_skill_view("u2-local")
    assert not (view / "my-private").exists()
    assert store.revisions(KIND_SKILL, _PROFILE, "my-private")  # A 的文件留在 A 的 profile
    assert cloud_skills.status()["installed_count"] == 0
