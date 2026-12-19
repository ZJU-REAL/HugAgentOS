"""Tool dispatch reads the frozen execution surface instead of re-enumerating it."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from agentscope.message import ToolCallBlock
from agentscope.skill import Skill, SkillLoaderBase
from agentscope.tool import FunctionTool
from agentscope.tool._response import ToolResponse

from core.llm.tools.ontology_toolkit import OntologyFilteredToolkit
from core.models.tool_schemas import FrozenToolSchemas


class CountingSkillLoader(SkillLoaderBase):
    def __init__(self) -> None:
        self.calls = 0

    async def list_skills(self):  # noqa: ANN201
        self.calls += 1
        return [Skill("skill-a", "Skill A", "/skills/a", "instructions", 0.0)]


def _tool(name: str) -> FunctionTool:
    def run(x: str = "") -> str:
        """Echo.

        Args:
            x: Input.
        """
        return x

    run.__name__ = name
    return FunctionTool(run)


def _state(groups=None):  # noqa: ANN001, ANN202
    return SimpleNamespace(tool_context=SimpleNamespace(activated_groups=list(groups or [])))


async def _call(toolkit, name):  # noqa: ANN001, ANN202
    items = [
        item
        async for item in toolkit.call_tool(
            ToolCallBlock(id="c1", name=name, input='{"x": "hi"}'), _state()
        )
    ]
    return items[-1]


@pytest.mark.asyncio
async def test_tool_calls_within_a_generation_never_list_skills_again():
    loader = CountingSkillLoader()
    toolkit = OntologyFilteredToolkit(tools=[_tool("echo")], skills_or_loaders=[loader])
    await toolkit.freeze_execution_surface([])
    assert loader.calls == 1

    for _ in range(5):
        tool = await toolkit.check_tool_available("echo", [])
        assert tool.name == "echo"
        response = await _call(toolkit, "echo")
        assert isinstance(response, ToolResponse) and response.state != "error"

    assert loader.calls == 1


@pytest.mark.asyncio
async def test_capability_guard_still_runs_per_call_against_the_index():
    guarded = []
    toolkit = OntologyFilteredToolkit(tools=[_tool("echo")])
    mcp_tool = toolkit.tool_groups[0].tools[0]
    mcp_tool.is_mcp, mcp_tool.mcp_name = True, "srv"

    def guard(name):  # noqa: ANN001, ANN202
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


@pytest.mark.asyncio
async def test_model_requests_of_one_generation_share_one_schema_value():
    loader = CountingSkillLoader()
    toolkit = OntologyFilteredToolkit(tools=[_tool("echo")], skills_or_loaders=[loader])

    first = await toolkit.get_tool_schemas([])
    again = await toolkit.get_tool_schemas([])
    assert isinstance(first, FrozenToolSchemas)
    assert again is first

    snapshot = await toolkit.freeze_execution_surface([])
    detached = snapshot.tool_schemas
    assert detached == first and detached is not first

    toolkit.invalidate_execution_surface()
    assert await toolkit.get_tool_schemas([]) is not first
    assert loader.calls == 2


# ── Progressive plugin activation against the frozen index ───────────────────


@pytest.mark.asyncio
async def test_activation_commit_reaches_dispatch_before_any_refreeze():
    from core.llm.tools.plugin_activation import _activation_stage

    toolkit = OntologyFilteredToolkit(tools=[_tool("echo")])
    await toolkit.freeze_execution_surface([])
    async with _activation_stage(toolkit, {"close_list": []}, None) as stage:
        stage.group.tools.append(_tool("plugin_echo"))

    # Committed means dispatchable: no later step of the activation (history
    # write, permission rules) can leave the toolkit serving the old index.
    assert (await toolkit.check_tool_available("plugin_echo", [])).name == "plugin_echo"
    assert (await _call(toolkit, "plugin_echo")).state != "error"
    assert "plugin_echo" in (await toolkit.freeze_execution_surface([])).tools


@pytest.mark.asyncio
async def test_a_rolled_back_activation_leaves_the_frozen_surface_alone():
    from core.llm.tools.plugin_activation import _activation_stage

    toolkit = OntologyFilteredToolkit(tools=[_tool("echo")])
    frozen = await toolkit.freeze_execution_surface([])
    with pytest.raises(RuntimeError):
        async with _activation_stage(toolkit, {"close_list": []}, None) as stage:
            stage.group.tools.append(_tool("plugin_echo"))
            raise RuntimeError("server unavailable")

    assert await toolkit.freeze_execution_surface([]) is frozen
    assert (await _call(toolkit, "plugin_echo")).state == "error"


class _ScriptedModel:
    """Calls ``activate``, then the tool it activated, then answers."""

    from agentscope.formatter import OpenAIChatFormatter

    formatter = OpenAIChatFormatter()
    model = "scripted"
    context_size = 32_768

    def __init__(self) -> None:
        self.tool_names: list[list[str]] = []

    async def __call__(self, messages, tools=None, **kwargs):  # noqa: ANN001, ANN201
        from agentscope.message import TextBlock
        from agentscope.model import ChatResponse, ChatUsage

        self.tool_names.append(sorted(s["function"]["name"] for s in tools or []))
        step = len(self.tool_names)
        if step == 1:
            content = [ToolCallBlock(id="t1", name="activate", input="{}")]
        elif step == 2:
            content = [ToolCallBlock(id="t2", name="plugin_echo", input='{"x": "from plugin"}')]
        else:
            content = [TextBlock(type="text", text="done")]
        return ChatResponse(
            content=content, is_last=True, usage=ChatUsage(input_tokens=1, output_tokens=1, time=0.01)
        )

    async def count_tokens(self, messages, tools=None):  # noqa: ANN001, ANN201
        return 1


@pytest.mark.asyncio
async def test_a_tool_activated_mid_turn_is_called_in_the_same_turn():
    from agentscope.message import UserMsg

    from core.llm.factory.tools.definitions import function_tool
    from core.llm.runtime.manifest_agent import ManifestBoundAgent
    from core.llm.tools.plugin_activation import _activation_stage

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
        async with _activation_stage(toolkit, {"close_list": []}, None) as stage:
            stage.group.tools.append(function_tool(plugin_echo))
        return "activated"

    toolkit.tool_groups[0].tools.append(function_tool(activate))
    model = _ScriptedModel()
    agent = ManifestBoundAgent(name="plugin-turn", system_prompt="rules", model=model, toolkit=toolkit)

    reply = await agent.reply(UserMsg(name="user", content="use the plugin"))

    assert reply.get_text_content() == "done"
    assert ran == ["from plugin"]
    assert "plugin_echo" not in model.tool_names[0]
    assert "plugin_echo" in model.tool_names[1]
