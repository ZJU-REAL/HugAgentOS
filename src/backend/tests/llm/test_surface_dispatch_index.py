"""Tool dispatch reads the frozen execution surface instead of re-enumerating it."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from agentscope.message import ToolCallBlock, UserMsg
from agentscope.tool import FunctionTool
from core.agent.assembly.tools.definitions import function_tool
from core.agent.loop.manifest_agent import ManifestBoundAgent
from core.agent.loop.toolkit import OntologyFilteredToolkit
from core.agent.tools.plugin_activation import PluginRuntime, _activation_stage
from core.models.chat.tool_schemas import FrozenToolSchemas
from tests.llm.conftest import CaptureModel
from tests.llm.context_test_support import CountingSkillLoader


def _tool(name: str) -> FunctionTool:
    def run(x: str = "") -> str:
        """Echo.

        Args:
            x: Input.
        """
        return x

    run.__name__ = name
    return FunctionTool(run)


async def _call(toolkit, name):
    state = SimpleNamespace(tool_context=SimpleNamespace(activated_groups=[]))
    call = ToolCallBlock(id="c1", name=name, input='{"x": "hi"}')
    return [item async for item in toolkit.call_tool(call, state)][-1]


@pytest.mark.asyncio
async def test_one_generation_lists_skills_once_and_shares_one_schema_value():
    loader = CountingSkillLoader()
    toolkit = OntologyFilteredToolkit(tools=[_tool("echo")], skills_or_loaders=[loader])
    first = await toolkit.get_tool_schemas([])
    assert isinstance(first, FrozenToolSchemas)
    for _ in range(3):
        assert (await toolkit.check_tool_available("echo", [])).name == "echo"
        assert (await _call(toolkit, "echo")).state != "error"
        assert await toolkit.get_tool_schemas([]) is first
    detached = (await toolkit.freeze_execution_surface([])).tool_schemas
    assert detached == first and detached is not first
    assert loader.calls == 1

    toolkit.invalidate_execution_surface()
    assert await toolkit.get_tool_schemas([]) is not first
    assert loader.calls == 2


@pytest.mark.asyncio
async def test_capability_guard_still_runs_per_call_against_the_index():
    guarded = []
    toolkit = OntologyFilteredToolkit(tools=[_tool("echo")])
    mcp_tool = toolkit.tool_groups[0].tools[0]
    mcp_tool.is_mcp, mcp_tool.mcp_name = True, "srv"

    def guard(name):
        guarded.append(name)
        return len(guarded) < 2  # revoked between the two calls

    toolkit.capability_guard = guard
    await toolkit.freeze_execution_surface([])

    first = await _call(toolkit, "echo")
    second = await _call(toolkit, "echo")
    assert guarded == ["srv", "srv"]
    assert first.state != "error"
    assert second.state == "error"


@pytest.mark.asyncio
async def test_hidden_tools_stay_out_of_the_index_and_dispatch():
    toolkit = OntologyFilteredToolkit(
        tools=[_tool("echo"), _tool("forbidden")], hidden_tools={"forbidden", "Skill"}
    )
    snapshot = await toolkit.freeze_execution_surface([])

    assert set(snapshot.tools) == {"echo"}
    assert [s["function"]["name"] for s in snapshot.model_tool_schemas] == ["echo"]
    response = await _call(toolkit, "forbidden")
    assert response.state == "error"
    assert "ToolNotFoundError" in response.content[0].text


@pytest.mark.asyncio
async def test_invalidation_makes_newly_appended_tools_dispatchable():
    toolkit = OntologyFilteredToolkit(tools=[_tool("echo")])
    first = await toolkit.freeze_execution_surface([])
    toolkit.tool_groups[0].tools.append(_tool("late"))

    # Still the frozen generation: the model has not been shown the new tool.
    assert "late" not in await toolkit._get_available_tools([])
    toolkit.invalidate_execution_surface()
    assert "late" in await toolkit._get_available_tools([])
    assert (await _call(toolkit, "late")).state != "error"

    second = await toolkit.freeze_execution_surface([])
    assert second.generation == first.generation + 1
    assert "late" in second.tools


# ── Progressive plugin activation against the frozen index ───────────────────


@pytest.mark.asyncio
async def test_a_rolled_back_activation_leaves_the_frozen_surface_alone():
    toolkit = OntologyFilteredToolkit(tools=[_tool("echo")])
    frozen = await toolkit.freeze_execution_surface([])
    with pytest.raises(RuntimeError):
        async with _activation_stage(PluginRuntime("u", "c", None, toolkit=toolkit, close_list=[])) as stage:
            stage.group.tools.append(_tool("plugin_echo"))
            raise RuntimeError("server unavailable")

    assert await toolkit.freeze_execution_surface([]) is frozen
    assert (await _call(toolkit, "plugin_echo")).state == "error"


class _ScriptedModel(CaptureModel):
    """Calls ``activate``, then the tool it activated, then answers."""

    async def __call__(self, messages, tools=None, **kwargs):
        response = await super().__call__(messages, tools, **kwargs)
        script = {1: ("activate", "{}"), 2: ("plugin_echo", '{"x": "from plugin"}')}
        if step := script.get(len(self.calls)):
            response.content = [ToolCallBlock(id=step[0], name=step[0], input=step[1])]
        return response


@pytest.mark.asyncio
async def test_a_tool_activated_mid_turn_is_called_in_the_same_turn():
    ran: list[str] = []

    def plugin_echo(x: str = "") -> str:
        """Echo from the plugin.

        Args:
            x: Input.
        """
        ran.append(x)
        return x

    toolkit = OntologyFilteredToolkit()

    async def activate() -> str:
        """Activate the plugin."""
        async with _activation_stage(PluginRuntime("u", "c", None, toolkit=toolkit, close_list=[])) as stage:
            stage.group.tools.append(function_tool(plugin_echo))
        return "activated"

    toolkit.tool_groups[0].tools.append(function_tool(activate))
    model = _ScriptedModel()
    agent = ManifestBoundAgent(name="plugin-turn", system_prompt="rules", model=model, toolkit=toolkit)

    reply = await agent.reply(UserMsg(name="user", content="use the plugin"))

    assert reply.get_text_content() == "done"
    assert ran == ["from plugin"]
    offered = [str(call["tools"]) for call in model.calls]
    assert "plugin_echo" not in offered[0] and "plugin_echo" in offered[1]
