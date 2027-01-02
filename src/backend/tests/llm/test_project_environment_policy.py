import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.selection import project_environment
from core.agent.assembly.selection.project_environment import ProjectEnvironmentPolicy
from core.capabilities.plugins.progressive_loading.models import (
    DeferredPlugin,
    ProgressiveResolution,
)
from fastapi import HTTPException
from tests.llm.conftest import FakeToolkit

_POLICY = ProjectEnvironmentPolicy(
    agent_ids=frozenset({"analyst"}),
    plugin_ids=frozenset({"charts"}),
    skill_ids=frozenset({"plot"}),
    mcp_ids=frozenset({"data"}),
)


def _plugin(name, **kwargs):
    return DeferredPlugin(install_id=name, slug=name, name=name, description="", **kwargs)


def test_history_and_explicit_lists_cannot_widen_project_registration():
    request = AgentRequest(
        enabled_skill_ids=["plot", "other"],
        enabled_mcp_ids=["data", "foreign"],
        visible_subagents=[{"agent_id": "analyst"}, {"agent_id": "foreign-agent"}],
    )
    _POLICY.restrict(request)
    assert request.enabled_skill_ids == ["plot"] and request.enabled_mcp_ids == ["data"]
    assert request.visible_subagents == [{"agent_id": "analyst"}]


@pytest.mark.parametrize(
    "outside",
    [
        {"required_mcp_ids": ["foreign"]},
        {"user_agent": SimpleNamespace(agent_id="foreign-agent")},
    ],
)
def test_explicit_outside_capability_is_rejected_before_assembly(outside):
    with pytest.raises(HTTPException) as error:
        _POLICY.check_invocation(AgentRequest(**outside))
    assert error.value.status_code == 403


def test_dynamic_plugin_loader_refuses_components_outside_frozen_environment():
    from core.agent.tools.plugin_activation import PluginRuntime, register_load_plugin

    toolkit, runtime = FakeToolkit(), PluginRuntime("u", "c", None, project_environment=_POLICY)
    register_load_plugin(toolkit, {"charts": _plugin("charts", mcp_ids=["foreign"])}, runtime)
    assert "未绑定" in str(asyncio.run(toolkit.fn("charts")).content)


def test_disallowed_plugin_sharing_a_loose_skill_does_not_hide_that_skill():
    deferred = [_plugin("outside", skill_ids=["plot"])]
    resolution = ProgressiveResolution(
        directory=deferred, deferred=deferred, deferred_skill_ids={"plot"}
    )
    request = AgentRequest(enabled_skill_ids=[], enabled_mcp_ids=[])
    assert _POLICY.restrict_plugins(resolution, request) is None
    assert request.enabled_skill_ids == ["plot"]


def test_custom_cloud_child_inherits_environment_without_file_context():
    from core.workspace.projects.local_workspace import child_project_context

    environment = {
        "project_id": "cloud-project",
        "project_environment_config": {"mode": "custom", "mcp_ids": ["data"]},
        "project_environment_effective": {"mcp_ids": ["data"]},
    }
    files = {"project_instructions": "private prompt", "project_folder_id": "folder"}
    assert child_project_context({"project_ctx": {**environment, **files}}) == environment


@pytest.mark.parametrize("project_available", [False, True])
def test_revocation_still_denies_and_logs_only_removed_ids(monkeypatch, caplog, project_available):
    current = replace(_POLICY, mcp_ids=frozenset()) if project_available else None
    monkeypatch.setattr(project_environment, "_resolve", lambda request: current)
    request = AgentRequest(run_id="run-test", project_environment=_POLICY)
    with pytest.raises(HTTPException) as error:
        project_environment.validate_project_environment(request)
    assert error.value.status_code == 403
    assert "project_environment_revoked run_id=run-test" in caplog.text
    assert "'mcp_ids': ['data']" in caplog.text
    assert f"project_available={project_available}" in caplog.text
