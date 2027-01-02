"""Desktop capability failures must not prevent an ordinary answer."""

from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import subprocess
import sys

import pytest
from agentscope.message import TextBlock, ToolCallBlock
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import ToolBase, ToolChunk

from core.foundation.harness.capability_errors import ViewUnavailable
from core.agent.assembly.tools.definitions import ToolAssembly
from core.agent.loop.state import AgentRuntimeState
from core.agent.loop.toolkit import OntologyFilteredToolkit
from core.agent.tools.reading.skill_tool import register_view_text_file
from features.desktop.capabilities import mcp_json, registry, runtime
from tests.features.desktop.capabilities._cloud_identity import publish_local_skill, skill_md


def test_full_factory_can_reply_when_selected_plugin_has_no_tools(tmp_path):
    script = r"""
import asyncio
from agentscope.message import TextBlock, UserMsg
from agentscope.model import ChatResponse, ChatUsage
import core.foundation.db.models
from core.foundation.db.engine import Base, engine
from core.agent import assembly as agent_factory
import core.capabilities.skills.loading.loader as skill_loader
Base.metadata.create_all(engine)
from core.chat.host import register as register_chat
register_chat()
from core.runs.host import register as register_runs
register_runs()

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
    agent, clients = await agent_factory.create_agent_executor(agent_factory.AgentRequest(
        disable_tools=True, run_id="empty-plugin-answer", max_iters=1,
        required_plugin_id="empty", required_plugin_name="UnavailableTestPlugin"))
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
    def publish(name, body="Original instructions"):
        return publish_local_skill(name, body=skill_md(name, body))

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








def test_explicitly_selected_switched_off_skill_is_frozen_and_readable(local_skill):
    local_skill("good")
    local_skill("off")
    registry.set_enabled("skill:local:off", False)
    default = runtime.prepare("default-off", "owner", skill_ids=["good", "off", "absent"])
    assert set(default.bindings) == {"good"} and "absent" in default.unavailable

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




@pytest.mark.asyncio
async def test_revoked_skill_returns_tool_error_and_other_skill_stays_readable(local_skill):
    local_skill("good")
    local_skill("disabled")
    run = runtime.prepare("reader", "owner", skill_ids=["good", "disabled"])
    collector = ToolAssembly()
    register_view_text_file(
        collector, [str(run.view_dir / n) for n in run.bindings], runtime.frozen_loader(run)
    )
    tool = next(t for t in list(collector) if t.name == "view_text_file")
    registry.set_enabled("skill:local:disabled", False)
    assert "Original instructions" not in str(await tool(file_path="/workspace/skills/disabled/SKILL.md"))
    assert "Original instructions" in str(await tool(file_path="/workspace/skills/good/SKILL.md"))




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
    calls = []

    class Tool(ToolBase):
        name, description, input_schema = "lookup", "Lookup", {"type": "object", "properties": {}}
        is_concurrency_safe, is_read_only, is_mcp, mcp_name = True, True, True, "one"

        async def check_permissions(self, *a, **kw):
            return PermissionDecision(behavior=PermissionBehavior.ALLOW)

        async def call(self, **kw):
            calls.append("called")
            return ToolChunk(content=[TextBlock(text="result")])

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
