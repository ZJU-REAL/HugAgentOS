"""Real SDK transports: run ownership, revocation and cancellation."""

import asyncio
from types import SimpleNamespace

import pytest
from agentscope.message import ToolCallBlock
from agentscope.tool import FunctionTool
from core.agent.loop.state import AgentRuntimeState
from core.agent.mcp.lifetime import discover
from tests.llm.mcp_test_support import (
    connected,
    http_cfg,
    leftover_owners,
    probe_server,
    stdio_cfg,
    stdio_server,
)

_ECHO = "@s.tool()\ndef echo(text: str) -> str: return text"


async def test_stdio_discovery_and_calls_can_cross_tasks_without_cross_task_cleanup(tmp_path):
    cfg = stdio_server(tmp_path, _ECHO, "owned")
    del cfg["transport"]  # inferred from the command
    resource = await discover("owned", cfg)

    async def call():
        return await resource.tools[0](text="run-owned")

    assert "run-owned" in str(await asyncio.create_task(call()))
    await asyncio.create_task(resource.close())
    owner = resource.session._owner
    assert owner.done() and not owner.cancelled()


@pytest.mark.parametrize("ending", ["server-exits", "cancelled"])
async def test_a_session_that_never_got_ready_leaves_no_owner(tmp_path, ending):
    exits = ending == "server-exits"
    body = "raise SystemExit(1)\n" if exits else "import time\ntime.sleep(300)\n"
    opening = asyncio.create_task(discover("never-ready", stdio_cfg(tmp_path, body)))
    if not exits:
        await asyncio.sleep(0.2)
        opening.cancel()
    with pytest.raises(Exception if exits else asyncio.CancelledError):
        await asyncio.wait_for(opening, 5)
    assert not leftover_owners("never-ready")


async def test_run_guard_handles_native_tools_and_revoked_mcp():
    from core.agent.loop.toolkit import OntologyFilteredToolkit

    calls = []

    async def local(value: str):
        calls.append(value)
        return value

    async with probe_server() as (url, intervals):
        async with connected("probe", http_cfg(url)) as resource:
            toolkit = OntologyFilteredToolkit(tools=[FunctionTool(local), *resource.tools])
            allowed = True
            toolkit.capability_guard = lambda name: allowed and name == "probe"

            async def call(name, arguments):
                block = ToolCallBlock(id=name, name=name, input=arguments)
                return [item async for item in toolkit.call_tool(block, AgentRuntimeState())]

            await call("local", '{"value":"local-ok"}')
            await call("probe", '{"item":1}')
            assert calls == ["local-ok"] and 1 in intervals
            allowed = False
            assert "本次调用未执行" in str(await call("probe", '{"item":2}'))
            assert 2 not in intervals


async def test_plugin_rollback_repeated_cancel_releases_every_stdio_owner(tmp_path):
    from core.agent.tools.plugin_activation import PluginRuntime, _ActivationStage

    cfg = stdio_cfg(
        tmp_path,
        """import anyio
from contextlib import asynccontextmanager
from mcp.server.mcpserver import MCPServer
@asynccontextmanager
async def lifespan(server):
    try:
        yield {}
    finally:
        await anyio.sleep(.3)
s = MCPServer("rollback", lifespan=lifespan)
@s.tool()
def echo(text: str) -> str: return text
s.run()
""",
    )
    live = SimpleNamespace(tools=[], skills_or_loaders=[])
    stage = _ActivationStage(
        PluginRuntime("u", "c", None, toolkit=SimpleNamespace(tool_groups=[live]), close_list=[])
    )
    resources = [await discover(f"rollback-{i}", cfg) for i in range(2)]
    for resource in resources:
        stage.own(resource)
    cleanup = asyncio.create_task(stage.discard())
    for _ in range(2):
        await asyncio.sleep(0.05)
        cleanup.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(cleanup, 10)
    assert all(r.session._stop.is_set() and r.session._owner.done() for r in resources)
    assert not stage._clients and not live.tools
