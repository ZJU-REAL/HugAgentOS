from features.desktop.bridge import gateway as bridge_gateway
from features.desktop.bridge import identity as bridge_identity
from features.desktop.capabilities import skill_views

"""Regressions for desktop identity, explicit bindings and immutable runs."""

import threading

import pytest
from features.desktop.capabilities import preparation, registry
from core.capabilities.reference import profile_id
from features.desktop.bridge import skills as cloud_skills
from features.desktop.bridge import bundles as bundles
from core.capabilities.manifest_protocol import build_skill_manifest, build_entity_manifest


from tests.features.desktop.capabilities.runtime_recovery_support import state, _zip, _intent, durable_index


def test_explicit_local_binding_does_not_get_cloud_config(index_db, monkeypatch):
    st = state("a")
    profile = profile_id(st["cloud_base"], "a")
    ctx = {
        "state": st,
        "profile": profile,
        "manifest_revision": "r1",
        "servers": [
            {"server_id": "search", "component": "search", "tools": [], "schema_hash": "hash"}
        ],
    }
    monkeypatch.setattr(bridge_gateway, 'bridge_context', lambda: ctx)
    monkeypatch.setattr(bridge_gateway, 'local_server_ids', lambda: {"search"})
    monkeypatch.setattr(bridge_gateway, 'mcp_json_local_declarations', lambda: {})
    monkeypatch.setattr(bridge_gateway, 'mcp_json_local_configs', lambda: {})
    registry.set_preference("mcp", "search", "mcp:local:search")
    assert bridge_gateway.apply_to_enabled_mcp_ids(["search"]) == ["search"]
    assert "search" not in bridge_gateway.cloud_gateway_mcp_configs()


def test_stale_skill_response_cannot_repopulate_switched_account(index_db, caps_root, monkeypatch):
    a, b = state("a"), state("b")
    current = [a]
    monkeypatch.setattr(bridge_identity, 'get_state', lambda: current[0])
    manifest = build_skill_manifest([])

    def fetch(_):
        current[0] = b
        cloud_skills.on_account_switch()
        return manifest

    monkeypatch.setattr(cloud_skills, "_fetch_manifest", fetch)
    monkeypatch.setattr(skill_views, 'rebuild_views', lambda _: {})
    monkeypatch.setattr('core.capabilities.skills.cache_refresh.refresh_skill_caches', lambda: None)
    cloud_skills.sync_blocking(a)
    assert cloud_skills.status()["revision"] == ""
    assert registry.list_installations() == []


def test_stale_agent_response_cannot_repopulate_switched_account(index_db, caps_root, monkeypatch):
    a, b = state("a"), state("b")
    current = [a]
    monkeypatch.setattr(bridge_identity, 'get_state', lambda: current[0])
    manifest = build_entity_manifest("agent", [])

    def fetch(*_):
        current[0] = b
        bundles.on_account_switch()
        return manifest

    monkeypatch.setattr(bundles, "_fetch", fetch)
    assert bundles.sync_kind("agent", a) is False
    assert bundles.status()["agent"]["revision"] == ""


def test_prepare_lock_is_free_while_a_download_is_in_flight(index_db, caps_root, monkeypatch):
    """One unreachable cloud once held the lock forever and froze every chat's on-demand preparation."""
    st, inst = _intent(monkeypatch)
    acquired = []

    def probe():
        acquired.append(preparation._prepare_lock.acquire(timeout=2))
        if acquired[0]:
            preparation._prepare_lock.release()

    def download(*_):
        other = threading.Thread(target=probe)
        other.start()
        other.join()
        return _zip({"SKILL.md": "v1"})

    monkeypatch.setattr(cloud_skills, "_download", download)
    cloud_skills.prepare_one(st, inst.install_id)
    assert acquired == [True] and registry.get(inst.install_id).ready


def test_prepare_failure_retains_previous_ready_revision(index_db, caps_root, monkeypatch):
    st, inst = _intent(monkeypatch)
    monkeypatch.setattr(cloud_skills, "_download", lambda *_: _zip({"SKILL.md": "v1"}))
    cloud_skills.prepare_one(st, inst.install_id)
    old = registry.get(inst.install_id).resolved_revision
    st, inst = _intent(monkeypatch, "v2")
    monkeypatch.setattr(
        cloud_skills, "_download", lambda *_: (_ for _ in ()).throw(RuntimeError("offline"))
    )
    with pytest.raises(RuntimeError):
        cloud_skills.prepare_one(st, inst.install_id)
    restored = registry.get(inst.install_id)
    assert restored.ready and restored.resolved_revision == old
    assert restored.payload["update_available"]


def test_switch_during_download_cannot_publish_old_account(index_db, caps_root, monkeypatch):
    from features.desktop.capabilities import store
    from core.foundation.harness.capability_errors import CloudUnavailable

    st, inst = _intent(monkeypatch)

    def download(*_):
        monkeypatch.setattr(bridge_identity, 'get_state', lambda: state("b"))
        return _zip({"SKILL.md": "v1"})

    monkeypatch.setattr(cloud_skills, "_download", download)
    with pytest.raises(CloudUnavailable):
        cloud_skills.prepare_one(st, inst.install_id)
    assert list(store.iter_components("skill", inst.profile_id)) == []
    assert not registry.get(inst.install_id).ready
