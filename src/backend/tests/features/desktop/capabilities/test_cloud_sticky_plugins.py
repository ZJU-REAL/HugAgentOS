"""Persisted cloud plugin selections retain their scoped dependency closure."""
from features.desktop.bridge import gateway as bridge_gateway
from features.desktop.bridge import identity as bridge_identity

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from core.agent import assembly as agent_factory
from features.desktop.capabilities import plugins, registry, runtime
from core.foundation.harness.capability_errors import PermissionDenied
from core.foundation.db.models import ChatSession, UserShadow
from core.capabilities.plugins import progressive_loading as plugin_loader
from core.capabilities.manifest_protocol import entity_content_hash
from tests.features.desktop.capabilities.test_cloud_plugin_binding_runtime import cloud_plugin, make_skill_ready
from tests.features.desktop.capabilities._cloud_identity import install_cloud_component
from tests.features.desktop.capabilities._factory_support import stub_factory_inputs
from tests.features.desktop.capabilities.runtime_recovery_support import durable_index, state  # noqa: F401


@pytest.fixture
def selected(durable_index, caps_root, monkeypatch):
    st, plugin, comp, skill = cloud_plugin(monkeypatch, durable_index)
    with durable_index() as db:
        db.add(UserShadow(user_id="local-owner", username="synthetic-owner"))
        db.add(ChatSession(chat_id="sticky-cloud", user_id="local-owner", title="synthetic"))
        db.commit()
    make_skill_ready(skill)
    return st, plugin, comp, skill


def activate(plugin):
    plugin_loader.record_plugin_activation("sticky-cloud", [plugin.install_id])
    return plugin_loader.resolve_sticky_plugin_capabilities(
        user_id="local-owner", chat_id="sticky-cloud"
    )


def publish_with_component(plugin, comp, field, ident):
    definition = json.loads(comp.entry_file.read_text())
    definition["components"][field] = [{"id": ident, "required": True}]
    files = plugins.plugin_manifest_files(definition)
    install_cloud_component(
        "plugin",
        plugin.key,
        files,
        entity_content_hash(files),
        profile=plugin.profile_id,
        payload=plugin.payload,
    )






@pytest.mark.parametrize("change", ["user", "account"])
def test_persisted_cloud_selection_rejects_identity_change(
    selected, monkeypatch, change
):
    _, plugin, _, _ = selected
    plugin_loader.record_plugin_activation("sticky-cloud", [plugin.install_id])
    user = "local-owner"
    if change == "user":
        user = "other-local-user"
    else:
        monkeypatch.setattr(bridge_identity, 'get_state', lambda: state("other-cloud-owner"))
    # 身份变了就是另一个人的东西，必须整体拒绝。
    with pytest.raises(PermissionDenied):
        plugin_loader.resolve_sticky_plugin_capabilities(user_id=user, chat_id="sticky-cloud")


def test_disabled_sticky_plugin_is_reported_and_the_chat_continues(selected):
    _, plugin, _, _ = selected
    registry.set_enabled(plugin.install_id, False)
    sticky = activate(plugin)
    assert sticky.install_ids == []
    assert sticky.unavailable_ids == [plugin.install_id]


def test_raw_explicit_cloud_id_is_saved_with_its_account_scope(selected):
    _, plugin, _, _ = selected
    plugin_loader.record_plugin_activation(
        "sticky-cloud", ["pack@cloud-owner"], user_id="local-owner"
    )
    assert plugin_loader.load_activated_plugin_slugs("sticky-cloud") == [plugin.install_id]


def test_soft_run_connector_honors_parent_plugin_disable(selected, monkeypatch):
    _, plugin, _, skill = selected
    run = runtime.prepare(
        "plugin-guard",
        "local-owner",
        skill_ids=[skill.key],
        plugin_ids=[plugin.install_id],
    )
    run = runtime.preflight(run, plugin_ids=[plugin.install_id], available_mcp=["pack-search"])
    assert plugin.install_id in run.dependency_report["connector_parents"]["pack-search"]
    run = replace(
        run,
        mcp_bindings={
            "pack-search": {
                "install_id": "mcp:" + plugin.profile_id + ":pack-search",
                "authorization_checked": True,
            }
        },
    )
    runtime.save(run)
    monkeypatch.setattr(bridge_gateway, 'cloud_gateway_mcp_configs', lambda *a, **kw: {"pack-search": {}})
    assert run.validate_tool_call("pack-search")
    registry.set_enabled(plugin.install_id, False)
    assert not run.validate_tool_call("pack-search")


@pytest.mark.asyncio
@pytest.mark.parametrize("selection", ["sticky", "mode", "unselected-mode"])
async def test_actual_factory_passes_selected_full_plugin_to_prepare_and_preflight(
    selected, monkeypatch, selection
):
    _, plugin, _, _ = selected
    if selection == "sticky":
        plugin_loader.record_plugin_activation("sticky-cloud", [plugin.install_id])
    mode = SimpleNamespace(
        plugin_ids=[plugin.install_id],
        manual_invoke_enabled=True,
        code_exec_enabled=False,
        skill_ids=[],
        mcp_server_ids=[],
    )
    servers = {"pack-search": {"transport": "stdio", "command": "synthetic-never-executed"}}
    stub_factory_inputs(monkeypatch, mcp_servers=servers)
    captured = {}
    real_prepare, real_preflight = runtime.prepare, runtime.preflight

    def prepare(*a, **kw):
        captured["prepare"] = list(kw["plugin_ids"])
        return real_prepare(*a, **kw)

    class PreflightReached(Exception):
        pass

    def preflight(*a, **kw):
        captured["preflight"] = list(kw["plugin_ids"])
        captured["report"] = real_preflight(*a, **kw).dependency_report
        raise PreflightReached()

    monkeypatch.setattr(runtime, "prepare", prepare)
    monkeypatch.setattr(runtime, "preflight", preflight)
    with pytest.raises(PreflightReached):
        await agent_factory.create_agent_executor(agent_factory.AgentRequest(
            current_user_id="local-owner",
            chat_id="sticky-cloud",
            run_id="sticky-factory",
            enabled_skill_ids=[],
            enabled_mcp_ids=[],
            enabled_kb_ids=[],
            turbo_mode=selection == "mode",
            mode_spec=mode,
        ))
    expected = [] if selection == "unselected-mode" else [plugin.install_id]
    assert captured["prepare"] == captured["preflight"] == expected
    assert captured["report"]["ready"]
    assert any(
        node["install_id"] == plugin.install_id for node in captured["report"]["nodes"]
    ) == bool(expected)
    if not expected:
        assert runtime.get("sticky-factory").profile is None


def test_saved_plugin_replay_uses_frozen_definition_after_manifest_update(selected):
    _, plugin, comp, skill = selected
    restored = activate(plugin)
    assert (restored.skill_ids, restored.mcp_ids) == ([skill.key], ["pack-search"])
    kwargs = dict(skill_ids=restored.skill_ids, plugin_ids=restored.install_ids)
    run = runtime.prepare("sticky-replay", "local-owner", **kwargs)
    first = runtime.preflight(run, available_mcp=restored.mcp_ids, plugin_ids=restored.install_ids)
    publish_with_component(plugin, comp, "agents", "new-unavailable-agent")
    replay = runtime.prepare("sticky-replay", "local-owner", **kwargs)
    replay = runtime.preflight(
        replay, available_mcp=restored.mcp_ids, plugin_ids=restored.install_ids
    )
    assert replay.dependency_report == first.dependency_report
    assert any(
        node["revision"] == comp.revision
        for node in replay.dependency_report["nodes"]
        if node["install_id"] == plugin.install_id
    )
    # 新的一轮按当前定义走：它要求一个不存在的智能体，所以这个插件被摘掉。
    fresh = runtime.prepare("sticky-next-turn", "local-owner", **kwargs)
    dropped = runtime.preflight(
        fresh, available_mcp=restored.mcp_ids, plugin_ids=restored.install_ids
    )
    assert dropped.unavailable["plugin:" + plugin.install_id] == "dependency_missing"
