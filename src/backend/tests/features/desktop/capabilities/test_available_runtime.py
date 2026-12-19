"""Desktop capability failures must not prevent an ordinary answer."""

from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import subprocess
import sys

import pytest

from core.harness.capability_errors import ViewUnavailable
from core.llm.factory.tools.definitions import ToolAssembly
from core.llm.tools.skill_tool import register_sandboxed_view_text_file
from features.desktop.capabilities import mcp_json, registry, runtime
from tests.features.desktop.capabilities._cloud_identity import publish_local_skill, skill_md


def test_full_factory_can_reply_when_selected_plugin_has_no_tools(tmp_path):
    script = r"""
import asyncio
from agentscope.message import TextBlock, UserMsg
from agentscope.model import ChatResponse, ChatUsage
import core.db.models
from core.db.engine import Base, engine
from core.llm import factory as agent_factory
import core.capabilities.skills.loader as skill_loader
Base.metadata.create_all(engine)
from core.runs.host import register
register()
from core.runs.tool_effects.host import register as register_effects
register_effects()

class EmptyLoader:
    def load_all_metadata(self): return {}
    def get_skill_dir(self, *args): return None
    def register_skills_to_toolkit(self, *args, **kwargs): return 0

class Model:
    from agentscope.formatter import OpenAIChatFormatter
    formatter = OpenAIChatFormatter()
    model, context_size = "offline-test", 32768
    calls = 0
    async def __call__(self, messages, tools=None, **kwargs):
        self.calls += 1
        return ChatResponse(content=[TextBlock(text="Plugin unavailable; we can continue.")],
            is_last=True, usage=ChatUsage(input_tokens=1, output_tokens=1, time=0.01))
    async def count_tokens(self, *args, **kwargs): return 1

skill_loader.get_skill_loader = lambda: EmptyLoader()
async def main():
    agent, clients = await agent_factory.create_agent_executor(
        disable_tools=True, run_id="empty-plugin-answer", max_iters=1,
        required_plugin_id="empty", required_plugin_name="UnavailableTestPlugin")
    assert "UnavailableTestPlugin" in agent._jx_compaction_system_prompt
    model = Model()
    agent.model = model
    agent.state.model_pinned = True
    await agent.reply(UserMsg(name="user", content="Please continue"))
    assert model.calls == 1
    for client in clients:
        await client.close()
asyncio.run(main())
"""
    env = {
        **os.environ,
        "DATABASE_URL": f"sqlite:///{tmp_path / 'factory.db'}",
        "REDIS_URL": "",
        "SANDBOX_TOOLS_ENABLED": "false",
        "HUGAGENT_CAPS_ROOT": str(tmp_path / "caps"),
    }
    result = subprocess.run(
        [sys.executable, "-c", script],
        env=env, cwd=Path(__file__).resolve().parents[6],
        capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stderr


@pytest.fixture
def local_skill(index_db, caps_root, isolated_local_skills):
    def publish(name, body="Original instructions", extra_files=None):
        md = body if body.startswith("---") else skill_md(name, body, description="Test skill")
        return publish_local_skill(name, body=md, extra_files=extra_files)

    return publish


def test_source_edits_do_not_change_an_already_running_turn(local_skill):
    """改一个本机技能会发布出新版本；已经开跑的那一轮仍然看到它冻结的那一版。"""
    local_skill("news")
    run = runtime.prepare("first", "owner", skill_ids=["news"])
    assert "Original" in (run.view_dir / "news" / "SKILL.md").read_text()
    local_skill("news", "Updated instructions")
    runtime.validate(run)
    assert "Original" in (run.view_dir / "news" / "SKILL.md").read_text()
    following = runtime.prepare("second", "owner", skill_ids=["news"])
    assert "Updated" in (following.view_dir / "news" / "SKILL.md").read_text()


def test_missing_skill_and_unselected_broken_skill_do_not_block(local_skill):
    local_skill("good")
    bad = local_skill("bad")
    bad.entry_file.unlink()
    run = runtime.prepare("missing", "owner", skill_ids=["good", "absent"])
    assert set(run.bindings) == {"good"}
    assert "absent" in run.unavailable
    runtime.validate(run)


def test_executable_scripts_stay_executable_in_the_view(local_skill):
    if os.name == "nt":
        pytest.skip("POSIX executable bits")
    local_skill("placeholder")
    component = local_skill("executable", extra_files={"run.sh": "#!/bin/sh\necho ready\n"})
    (component.path / "run.sh").chmod(0o755)
    run = runtime.prepare("executable", "owner", skill_ids=["executable"])
    assert os.access(run.view_dir / "executable" / "run.sh", os.X_OK)


def test_disabled_skill_disappears_without_blocking_other_skills(local_skill):
    local_skill("good")
    local_skill("disabled")
    run = runtime.prepare("disabled", "owner", skill_ids=["good", "disabled"])
    registry.set_enabled("skill:local:disabled", False)
    runtime.view_for_execution(run.run_id, "owner")
    assert (run.view_dir / "good" / "SKILL.md").is_file()
    assert not (run.view_dir / "disabled").exists()


def test_explicitly_selected_switched_off_skill_is_frozen_and_readable(local_skill):
    local_skill("good")
    local_skill("off")
    registry.set_enabled("skill:local:off", False)
    default = runtime.prepare("default-off", "owner", skill_ids=["good", "off"])
    assert "off" not in default.bindings

    run = runtime.prepare("explicit-off", "owner", skill_ids=["good", "off"], explicit_skill_ids=["off"])
    assert run.bindings["off"]["explicit_selection"] is True
    assert "explicit_selection" not in run.bindings["good"]
    assert "off" not in runtime.preflight(run, available_models=set()).unavailable
    runtime.view_for_execution(run.run_id, "owner")
    assert (run.view_dir / "off" / "SKILL.md").is_file()

    # Removal still revokes the selection.
    registry.set_state("skill:local:off", "removed")
    runtime.view_for_execution(run.run_id, "owner")
    assert not (run.view_dir / "off").exists()


def test_foreign_directory_is_preserved_and_the_run_stops(local_skill):
    """视图里冒出一个真实目录：既不能删掉用户的东西，也不能把它交给沙箱。"""
    local_skill("good")
    local_skill("disabled")
    run = runtime.prepare("foreign", "owner", skill_ids=["good", "disabled"])
    foreign = run.view_dir / "disabled"
    foreign.unlink()
    foreign.mkdir()
    (foreign / "private.txt").write_text("keep")
    with pytest.raises(ViewUnavailable):
        runtime.rebuild(run)
    assert (foreign / "private.txt").read_text() == "keep"


def test_edited_required_dependency_is_included_and_usable(local_skill):
    parent = local_skill("parent")
    local_skill("child")
    parent_md = parent.entry_file.read_text().replace(
        "description: Test skill",
        "description: Test skill\ndependencies:\n  - kind: skill\n    id: child",
    )
    local_skill("parent", parent_md)
    local_skill("child", "Updated instructions")
    run = runtime.prepare("dependencies", "owner", skill_ids=["parent"])
    assert set(run.bindings) == {"parent", "child"}
    checked = runtime.preflight(run, available_models=set())
    assert not checked.unavailable
    assert "Updated" in (checked.view_dir / "child" / "SKILL.md").read_text()


@pytest.mark.asyncio
async def test_revoked_skill_returns_tool_error_and_other_skill_stays_readable(local_skill):
    local_skill("good")
    local_skill("disabled")
    run = runtime.prepare("reader", "owner", skill_ids=["good", "disabled"])
    collector = ToolAssembly()
    register_sandboxed_view_text_file(
        collector, [str(run.view_dir / n) for n in run.bindings], runtime.frozen_loader(run)
    )
    tool = next(t for t in list(collector) if t.name == "view_text_file")
    registry.set_enabled("skill:local:disabled", False)
    assert "Original instructions" not in str(await tool(file_path="/workspace/skills/disabled/SKILL.md"))
    assert "Original instructions" in str(await tool(file_path="/workspace/skills/good/SKILL.md"))


def test_connector_update_excludes_only_changed_binding(local_skill):
    run = runtime.prepare("connector-update", "owner", skill_ids=[])
    first = {"one": {"command": "old"}, "two": {"command": "stable"}}
    runtime.bind_mcp(run, first, None)
    changed = runtime.bind_mcp(run, {"one": {"command": "new"}, "two": first["two"]}, None)
    assert set(changed) == {"two"}
    assert runtime.get(run.run_id).unavailable["mcp:one"] == "connector_changed"
    runtime.rebuild(run)
    assert runtime.get(run.run_id).mcp_frozen
    assert runtime.get(run.run_id).unavailable["mcp:one"] == "connector_changed"


def test_interrupted_run_drops_only_the_changed_skill(local_skill):
    """中断之后有人动了已发布的版本目录：恢复时只摘掉这一个，其余照常可用。"""
    local_skill("good")
    changed = local_skill("changed")
    runtime.prepare("legacy", "owner", skill_ids=["good", "changed"])
    changed.entry_file.write_text("Changed after interruption")
    resumed = runtime.prepare("legacy", "owner", skill_ids=["good", "changed"])
    assert resumed.unavailable["changed"] == "integrity_failed"
    assert (resumed.view_dir / "good" / "SKILL.md").is_file()
    assert not (resumed.view_dir / "changed").exists()


@pytest.mark.asyncio
async def test_connector_disabled_midrun_never_calls_underlying_tool(local_skill, monkeypatch):
    from agentscope.message import TextBlock, ToolCallBlock
    from agentscope.permission import PermissionBehavior, PermissionDecision
    from agentscope.tool import ToolBase
    from core.llm.runtime.state import AgentRuntimeState
    from core.llm.tools.ontology_toolkit import OntologyFilteredToolkit

    calls = []

    class Tool(ToolBase):
        name, description, input_schema = "lookup", "Lookup", {"type": "object", "properties": {}}
        is_concurrency_safe, is_read_only, is_mcp, mcp_name = True, True, True, "one"

        async def check_permissions(self, *a, **kw):
            return PermissionDecision(behavior=PermissionBehavior.ALLOW)

        async def call(self, **kw):
            calls.append("called")
            return ToolChunk(content=[TextBlock(text="result")])

    from agentscope.tool import ToolChunk

    run = runtime.prepare("connector-disabled", "owner", skill_ids=[])
    run = replace(
        run, mcp_bindings={"one": {"install_id": "mcp:local-json:one", "authorization_checked": True}}
    )
    toolkit = OntologyFilteredToolkit(tools=[Tool()])
    toolkit.capability_guard = run.validate_tool_call
    assert (await toolkit.get_tool_schemas())[0]["function"]["name"] == "lookup"
    monkeypatch.setattr(mcp_json, "local_server_configs", lambda: {})
    result = [
        chunk async for chunk in toolkit.call_tool(ToolCallBlock(id="call", name="lookup", input="{}"), AgentRuntimeState())
    ]
    assert not calls and "result" not in str(result)
