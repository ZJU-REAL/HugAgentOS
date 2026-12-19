"""Regressions for desktop identity, explicit bindings and immutable runs."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.capabilities.agents.base import UserAgentBaseService
from core.harness.capability_errors import CloudUnavailable, PermissionDenied
from features.desktop.bridge import identity as bridge_identity, skills as cloud_skills
from features.desktop.capabilities import agents, plugins, registry, runtime, skill_account, skill_candidates, skills, view
from tests.features.desktop.capabilities._cloud_identity import publish_local_skill, skill_md
from tests.features.desktop.capabilities.runtime_recovery_support import _intent, _zip, durable_index, state


def _prepare_cloud_skill(monkeypatch, *, authorized: bool = True):
    monkeypatch.setattr(skill_account, "current_local_user_id", lambda: "owner")
    monkeypatch.setattr(skill_candidates, "builtin_candidates", lambda: [])
    st, inst = _intent(monkeypatch)
    monkeypatch.setattr(cloud_skills, "_download", lambda *_: _zip({"SKILL.md": "v1"}))
    cloud_skills.prepare_one(st, inst.install_id)
    if authorized:
        monkeypatch.setattr(bridge_identity, "ensure_current_authorization", lambda *_: None)
    return st, inst


@pytest.mark.parametrize("method", ["get_by_id", "get_raw_by_id"])
def test_cloud_agent_details_cannot_cross_local_user_identity(index_db, caps_root, monkeypatch, method):
    current = agents.AgentDefinition(agent_id="private-agent", name="Private", origin="cloud")
    monkeypatch.setattr(agents, "account_definition", lambda _: current)
    monkeypatch.setattr(agents, "account_definitions", lambda: [current])
    monkeypatch.setattr(skill_account, "account_authorized_for", lambda uid: uid == "current-user")
    service = object.__new__(UserAgentBaseService)
    service.repo = SimpleNamespace(get_by_id=lambda _: None)
    with pytest.raises(LookupError):
        getattr(service, method)("private-agent", "old-user")
    assert getattr(service, method)("private-agent", "current-user") is not None
    assert not agents.resolve_visible("old-user", []).chosen
    assert agents.resolve_visible("current-user", []).chosen["Private"].install_id == "agent:local:private-agent"


def test_unselected_cloud_skill_does_not_block_local_run_offline(durable_index, caps_root, monkeypatch):
    _prepare_cloud_skill(monkeypatch, authorized=False)
    publish_local_skill("local-copy", body="offline")
    monkeypatch.setattr(
        bridge_identity,
        "ensure_current_authorization",
        lambda *_: (_ for _ in ()).throw(CloudUnavailable("offline")),
    )
    run = runtime.prepare("offline-local", "owner", skill_ids=["local-copy"])
    assert run.profile is None and set(run.bindings) == {"local-copy"}
    assert runtime.frozen_loader(run).get_skill_dir("example") is None
    monkeypatch.setattr(bridge_identity, "get_state", lambda: None)
    runtime.validate(run, user_id="owner")
    with pytest.raises(PermissionDenied):
        runtime.validate(run, user_id="someone-else")


def test_cloud_skill_declared_by_agent_is_included_in_frozen_selection(durable_index, caps_root, monkeypatch):
    _, inst = _prepare_cloud_skill(monkeypatch)
    definition = agents.AgentDefinition(
        agent_id="declare", name="Declare", dependencies=[{"kind": "skill", "id": "example"}]
    )
    run = runtime.prepare("agent-dependency", "owner", skill_ids=[], agent_definition=definition)
    assert run.profile == inst.profile_id and "example" in run.bindings


def test_cloud_skill_declared_by_selected_plugin_is_frozen(durable_index, caps_root, monkeypatch):
    _, inst = _prepare_cloud_skill(monkeypatch)
    plugins.publish_local_plugin(
        {"slug": "pack", "install_id": "pack@owner", "components": {"skills": ["example"]}},
        owner_user_id="owner",
    )
    run = runtime.prepare("plugin-dependency", "owner", skill_ids=[], plugin_ids=["pack@owner"])
    assert "example" in run.bindings and run.profile == inst.profile_id
    assert runtime.preflight(run, plugin_ids=["pack@owner"]).dependency_report["ready"]


def test_local_agent_replay_does_not_depend_on_cloud_session(durable_index, caps_root, monkeypatch):
    current = [state("a")]
    monkeypatch.setattr(bridge_identity, "get_state", lambda: current[0])
    definition = agents.AgentDefinition(agent_id="local", name="Local", system_prompt="offline")
    runtime.pin_agent_definition("local-agent", "owner", definition)
    current[0] = None
    updated = agents.AgentDefinition(agent_id="local", name="Local", system_prompt="new")
    assert runtime.pin_agent_definition("local-agent", "owner", updated).system_prompt == "offline"


def test_prepared_run_is_materialized_once_before_loading(
    durable_index, caps_root, monkeypatch, isolated_local_skills
):
    publish_local_skill("example", body=skill_md("example", "v1", description="sample"), owner=None)
    builds = []
    build = view.build_view

    def counted_build(*args, **kwargs):
        builds.append(args[0])
        return build(*args, **kwargs)

    monkeypatch.setattr(view, "build_view", counted_build)
    run = runtime.prepare("single-materialization", "u", skill_ids=["example"])
    assert runtime.frozen_loader(run).get_skill_dir("example") is not None
    assert len(builds) == 1
    skills.bump_view_generation()
    assert runtime.frozen_loader(run).get_skill_dir("example") is not None
    assert len(builds) == 2


@pytest.mark.parametrize("change", ["none", "bytes", "disabled", "removed"])
def test_changed_grant_or_package_drops_only_that_skill(durable_index, caps_root, monkeypatch, change):
    """授权撤销或字节改动之后，这一份立刻从视图里摘掉，读取方再也拿不到它。"""
    monkeypatch.setattr(skill_candidates, "builtin_candidates", lambda: [])
    comp = publish_local_skill("gate-test", body="initial")
    run = runtime.prepare("gate-" + change, "owner", skill_ids=["gate-test"])
    assert runtime.frozen_loader(run).get_skill_dir("gate-test")
    runtime.bind_mcp(run, {}, None)
    if change == "bytes":
        (comp.path / "SKILL.md").write_text("changed")
    elif change == "disabled":
        registry.set_enabled("skill:local:gate-test", False)
    elif change == "removed":
        registry.mark_removed("skill:local:gate-test")
    finished = runtime.preflight(run, available_models=set())
    if change == "none":
        assert "gate-test" not in finished.unavailable
        assert runtime.frozen_loader(finished).get_skill_dir("gate-test")
        return
    assert "gate-test" in runtime.get(run.run_id, scope_id=run.scope_id).unavailable
    assert not (run.view_dir / "gate-test").exists()


def test_identical_local_publication_does_not_invalidate_resolution(index_db, caps_root):
    first = publish_local_skill("stable", body="same")
    before = registry.generation(), skills.view_generation()
    second = publish_local_skill("stable", body="same")
    assert first == second
    assert (registry.generation(), skills.view_generation()) == before
    publish_local_skill("stable", body="same", owner="changed")
    assert registry.generation() > before[0]
    assert skills.view_generation() > before[1]


def test_missing_view_target_never_reaches_the_sandbox(
    durable_index, caps_root, monkeypatch, isolated_local_skills
):
    """冻结的版本目录不见了：视图里不能留下这个名字，也不能悄悄指向别处。"""
    publish_local_skill("example", body="v1", owner=None)
    run = runtime.prepare("missing-view-target", "u", skill_ids=["example"])
    monkeypatch.setattr("features.desktop.capabilities.runtime.state._component", lambda binding: None)
    runtime.rebuild(run)
    assert "example" in runtime.get("missing-view-target").unavailable
    assert not (run.view_dir / "example").exists()
