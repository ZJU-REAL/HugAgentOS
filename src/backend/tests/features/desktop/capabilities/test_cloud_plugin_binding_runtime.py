"""Cloud-only plugin bindings reach the actual factory and explain blocked runs."""
from features.desktop.bridge import identity as bridge_identity
from features.desktop.capabilities import skill_account
from features.desktop.capabilities import skill_candidates

import json
import pytest
from core.agent.assembly.selection.capabilities import expand_plugin_bindings
from features.desktop.capabilities import plugins, registry, runtime, store
from core.capabilities.reference import cloud_ref, profile_id
from core.foundation.harness.capability_errors import IntegrityFailed
from core.capabilities.manifest_protocol import entity_content_hash, skill_content_hash
from tests.features.desktop.capabilities._cloud_identity import install_cloud_component
from tests.features.desktop.capabilities.runtime_recovery_support import state, durable_index  # noqa: F401
from tests.db_support import share_factory


def cloud_plugin(monkeypatch, index_db):
    st = state("cloud-owner")
    monkeypatch.setattr(bridge_identity, 'get_state', lambda: st)
    monkeypatch.setattr(skill_account, 'current_local_user_id', lambda: "local-owner")
    monkeypatch.setattr(skill_candidates, 'builtin_candidates', lambda: [])
    monkeypatch.setattr(bridge_identity, 'ensure_current_authorization', lambda: None)
    share_factory(monkeypatch, index_db)
    profile = profile_id(st["cloud_base"], "cloud-owner")
    definition = {
        "slug": "pack",
        "install_id": "pack@cloud-owner",
        "components": {"skills": ["pack-skill"], "mcp": ["pack-search"]},
    }
    files = plugins.plugin_manifest_files(definition)
    inst, comp = install_cloud_component(
        "plugin",
        "pack",
        files,
        entity_content_hash(files),
        profile=profile,
        payload={"cloud_install_id": "pack@cloud-owner"},
    )
    skill = registry.upsert(
        profile_id=profile,
        ref=cloud_ref(st["cloud_base"], "skill", "pack-skill", scope="private"),
        content_hash=skill_content_hash("private script", {}),
    )
    return st, inst, comp, skill


def make_skill_ready(skill):
    files = {"SKILL.md": "private script"}
    install_cloud_component(
        "skill", skill.key, files, skill.content_hash, profile=skill.profile_id
    )


def test_factory_expands_cloud_plugin_without_local_installed_plugin_row(
    durable_index, caps_root, monkeypatch
):
    st, plugin, comp, skill = cloud_plugin(monkeypatch, durable_index)
    skill_ids, mcp_ids = expand_plugin_bindings(["pack@cloud-owner"], user_id="local-owner")
    assert skill_ids == ["pack-skill"] and mcp_ids == ["pack-search"]
    assert not registry.get(skill.install_id).ready
    assert store.revisions("skill", skill.profile_id, skill.key) == []
    # 云端技能还没下载下来：这一份记成不可用，不影响这一轮别的能力。
    not_prepared = runtime.prepare(
        "not-auto-prepared", "local-owner", skill_ids=skill_ids, plugin_ids=["pack@cloud-owner"]
    )
    assert "pack-skill" in not_prepared.unavailable
    make_skill_ready(skill)
    run = runtime.prepare(
        "explicitly-prepared", "local-owner", skill_ids=skill_ids, plugin_ids=["pack@cloud-owner"]
    )
    ready = runtime.preflight(run, plugin_ids=["pack@cloud-owner"], available_mcp=mcp_ids)
    assert ready.dependency_report["ready"]


def test_cloud_plugin_binding_discovery_rejects_other_account_and_tampered_definition(
    index_db, caps_root, monkeypatch
):
    st, plugin, comp, skill = cloud_plugin(monkeypatch, index_db)
    assert plugins.cloud_binding_ids(["pack@cloud-owner"], user_id="someone-else") == ([], [])
    comp.entry_file.write_text(json.dumps({"components": {"mcp": ["substituted"]}}))
    with pytest.raises(IntegrityFailed):
        plugins.cloud_binding_ids(["pack@cloud-owner"], user_id="local-owner")


