"""Declarative tool-permission registry and pre-dispatch enforcement."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from agentscope.message import ToolResultState
from agentscope.state import AgentState
from agentscope.tool._response import ToolChunk, ToolResponse
from core.agent.assembly.construction.middleware_stack import default_allow_builtin_tools
from core.agent.assembly.tools.definitions import ToolAssembly, function_tool
from core.agent.loop.toolkit import OntologyFilteredToolkit
from core.workspace.sandbox.constants import DOMAIN_LOCAL_COMMAND, DOMAIN_LOCAL_PATH, DOMAIN_MYSPACE
from core.workspace.sandbox.permissions.models import Grant, Policy
from core.workspace.sandbox.permissions.tickets import (
    CURRENT_PERMISSION_TICKET,
    PermissionRuntime,
    ToolPermissionSpec,
)
from core.workspace.sandbox.permissions.tool_specs import (
    ToolPermissionRegistry,
    builtin_tool_permission,
    local_command_tool,
    local_path_tool,
)
from tests.llm.conftest import local_gate_context, make_permission_service, make_tool_call
from tests.orchestration.hook_support import permission_adapter


def allow_tool() -> ToolPermissionSpec:
    return ToolPermissionSpec("allow", lambda _args, _runtime: ())


async def brand_new_tool(value: int = 0) -> ToolChunk:
    content = [{"type": "text", "text": str(value)}]
    return ToolChunk(content=content, state=ToolResultState.SUCCESS)


def test_registry_treats_missing_as_normal_and_rejects_conflicts():
    registry = ToolPermissionRegistry()
    assert registry.get("new_tool") is None
    registry.register("Read", local_path_tool("file_path", "read"), source="native")
    with pytest.raises(ValueError, match="conflicting permission declarations"):
        registry.register("Read", allow_tool(), source="other")

    tools = ToolAssembly()
    tools.append(function_tool(brand_new_tool))
    assert "brand_new_tool" not in tools.permission_specs
    tools.append(function_tool(brand_new_tool, dispatch_spec=allow_tool()))
    assert tools.permission_specs["brand_new_tool"].key == "allow"


async def _dispatch(service, call, handler):
    agent = SimpleNamespace(state=SimpleNamespace(run_id="run-1", context=[]))
    adapter = permission_adapter(service)
    return [item async for item in adapter.on_acting(agent, {"tool_call": call}, handler)]


@pytest.mark.parametrize(
    "entries,chat_id,tool_name,decision",
    [
        ((), None, "brand_new_tool", "allow_unregistered"),
        ((("safe", allow_tool()),), "chat-1", "safe", "allow"),
    ],
    ids=["unregistered-no-ticket", "registered-binds-ticket"],
)
async def test_middleware_ticket_binding_matches_registration(
    entries, chat_id, tool_name, decision
):
    service = make_permission_service(*entries, chat_id=chat_id, interactive=bool(entries))
    call = make_tool_call(tool_name, {"value": 1})
    seen = []

    async def handler(**_kwargs):
        seen.append(CURRENT_PERMISSION_TICKET.get())
        yield ToolResponse(state=ToolResultState.SUCCESS)

    [event] = await _dispatch(service, call, handler)
    assert event.metadata["permission"]["decision"] == decision
    assert seen[0].matches(call) if entries else seen == [None]
    assert CURRENT_PERMISSION_TICKET.get() is None


async def test_concurrent_governed_calls_each_see_their_own_ticket():
    """Several calls of one model round overlap; each body reads back its own ticket."""
    service = make_permission_service(("Read", local_path_tool("file_path", "read")))
    observed, barrier = {}, asyncio.Barrier(2)

    async def dispatch(call_id):
        async def handler(**_kwargs):
            await barrier.wait()  # both calls are inside their handler here
            observed[call_id] = CURRENT_PERMISSION_TICKET.get().tool_call_id
            yield ToolResponse(id=call_id)

        path = {"file_path": f"/workspace/{call_id}.txt"}
        await _dispatch(service, make_tool_call("Read", path, call_id=call_id), handler)

    await asyncio.gather(dispatch("a"), dispatch("b"))
    assert observed == {"a": "a", "b": "b"}


async def test_ticket_is_cleared_even_when_the_tool_raises():
    async def failing(**_kwargs):
        raise RuntimeError("tool exploded")
        yield  # pragma: no cover - generator marker

    with pytest.raises(RuntimeError):
        await _dispatch(
            make_permission_service(("safe", allow_tool())), make_tool_call("safe", {}), failing
        )
    assert CURRENT_PERMISSION_TICKET.get() is None


@pytest.mark.parametrize("governed", [True, False])
async def test_toolkit_dispatch_requires_a_ticket_for_governed_tools_only(governed):
    entries = [("brand_new_tool", allow_tool())] if governed else []
    toolkit = OntologyFilteredToolkit(tools=[function_tool(brand_new_tool)])
    toolkit.set_tool_permission_service(make_permission_service(*entries))
    call = make_tool_call("brand_new_tool", {"value": 7})
    events = [item async for item in toolkit.call_tool(call, AgentState())]
    refused = "PermissionEnforcementError" in str(events[-1].content)
    assert refused is governed
    assert events[-1].state == (ToolResultState.ERROR if governed else ToolResultState.SUCCESS)


async def test_local_command_ticket_carries_os_sandbox_constraints():
    service = make_permission_service(("bash", local_command_tool()))
    with local_gate_context(grants=[Grant("/data/project", "readwrite")]):
        outcome = await service.authorize(make_tool_call("bash", {"command": "ls"}))
    command = outcome.ticket.local_command
    assert outcome.proceed is True and command.approval_mode == "ask" and command.confined is True
    assert "/data/project" in command.access.writable_roots


async def test_resolver_failure_is_denied_instead_of_failing_open():
    def broken(_args, _runtime):
        raise RuntimeError("boom")

    service = make_permission_service(("bash", replace(local_command_tool(), resolver=broken)))
    outcome = await service.authorize(make_tool_call("bash", {"command": "ls"}))
    assert outcome.proceed is False and outcome.payload["blocked"] is True
    assert "权限声明解析失败" in outcome.payload["error"]


@pytest.mark.parametrize(
    "tool_name,args,domain",
    [
        ("Write", {"file_path": "/workspace/myspace/user-1/report.docx"}, DOMAIN_MYSPACE),
        ("Edit", {"file_path": "/workspace/myspace/user-1/report.docx"}, DOMAIN_MYSPACE),
        ("Write", {"file_path": "/myspace/a.txt"}, DOMAIN_MYSPACE),
        ("Write", {"file_path": "/workspace/scratch/tmp.txt"}, DOMAIN_LOCAL_PATH),
        ("Write", {"file_path": "/workspace/myspace/user-2/x.txt"}, DOMAIN_LOCAL_PATH),
        # An omitted path falls back to the tool's default.
        ("Glob", {"pattern": "*.py"}, DOMAIN_LOCAL_PATH),
        ("Grep", {"pattern": "*.py"}, DOMAIN_LOCAL_PATH),
    ],
)
def test_builtin_path_tools_name_the_domain_they_touch(tool_name, args, domain):
    runtime = PermissionRuntime(
        chat_id="chat-1", user_id="user-1", interactive=True, approval_available=True
    )
    intents = builtin_tool_permission(tool_name).resolver({"content": "x", **args}, runtime)
    assert (DOMAIN_MYSPACE in {i.domain for i in intents}) is (domain == DOMAIN_MYSPACE)
    assert domain in {i.domain for i in intents}


async def _unattended(tool_name, args):
    service = make_permission_service(tool_name, interactive=False, default_allow=True)
    return await service.authorize(make_tool_call(tool_name, args))


async def test_trusted_unattended_run_skips_confirmation_but_stays_confined():
    written = await _unattended("Write", {"file_path": "/myspace/a.txt", "content": "x"})
    assert written.proceed is True and written.audit["decision"] == "allow_trusted_unattended"
    assert written.ticket.authorizes_path("/workspace/myspace/user-1/a.txt", "write")

    with patch("core.foundation.config.local_mode.local_mode_enabled", return_value=True):
        bash = await _unattended("Bash", {"command": "touch /tmp/x"})
    assert bash.proceed is True and bash.audit["decision"] == "allow_trusted_unattended"
    assert [intent.domain for intent in bash.ticket.intents] == [DOMAIN_LOCAL_COMMAND]
    command = bash.ticket.local_command
    assert (command.command, command.approval_mode) == ("touch /tmp/x", "ask")
    assert command.confined is True


async def test_trusted_unattended_run_still_obeys_a_policy_denial():
    with local_gate_context(policy=Policy(out_of_scope="block")):
        outcome = await _unattended("Read", {"file_path": "/etc/shadow"})
    assert outcome.proceed is False and outcome.ticket is None
    assert outcome.audit["decision"] == "deny"


@pytest.mark.parametrize(
    "channel_origin,automation_run,expected",
    [
        (None, False, False),
        ({}, False, False),
        ({"channel_id": "feishu-bot"}, False, True),
        (None, True, True),
    ],
)
def test_only_external_channels_and_automation_default_allow_builtins(
    channel_origin, automation_run, expected
):
    allowed = default_allow_builtin_tools(
        channel_origin=channel_origin, automation_run=automation_run
    )
    assert allowed is expected
