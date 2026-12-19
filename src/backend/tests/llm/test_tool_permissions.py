"""Declarative tool-permission registry and pre-dispatch enforcement."""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest
from agentscope.message import ToolResultState
from agentscope.state import AgentState
from agentscope.tool._response import ToolChunk, ToolResponse
from core.llm.factory.tools.definitions import ToolAssembly, function_tool
from core.llm.tools.ontology_toolkit import OntologyFilteredToolkit
from core.sandbox.permissions.dispatch_models import CURRENT_PERMISSION_TICKET
from core.sandbox.permissions.models import Grant
from core.sandbox.permissions.tool_specs import (
    ToolPermissionRegistry,
    allow_tool,
    local_command_tool,
    local_path_tool,
)
from tests.llm.conftest import local_gate_context, make_permission_service, make_tool_call
from tests.orchestration.hook_support import permission_adapter


def test_registry_treats_missing_as_normal_and_rejects_conflicts():
    registry = ToolPermissionRegistry()
    assert registry.get("new_tool") is None
    registry.register("Read", local_path_tool("file_path", "read"), source="native")
    with pytest.raises(ValueError, match="conflicting permission declarations"):
        registry.register("Read", allow_tool(), source="other")


def test_native_tool_registration_does_not_require_a_declaration():
    async def brand_new_tool() -> ToolResponse:
        return ToolResponse()

    collector = ToolAssembly()
    collector.append(function_tool(brand_new_tool))
    assert "brand_new_tool" not in collector.permission_specs
    collector.append(function_tool(brand_new_tool, dispatch_spec=allow_tool()))
    assert collector.permission_specs["brand_new_tool"].key == "allow"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chat_id,tool_name,args",
    [(None, "brand_new_tool", {"value": 1}), ("chat-1", "install_plugin", {"slug": "daily-report"})],
    ids=["native-unregistered", "mcp-mutation-unregistered"],
)
async def test_unregistered_tools_pass_without_a_ticket(chat_id, tool_name, args):
    outcome = await make_permission_service(chat_id=chat_id, interactive=False).authorize(
        make_tool_call(tool_name, args, call_id="tc-1")
    )
    assert outcome.proceed is True and outcome.ticket is None and outcome.audit["decision"] == "allow_unregistered"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "entries,chat_id,interactive,tool_name,expected_decision,expect_ticket",
    [
        ((), None, False, "brand_new_tool", "allow_unregistered", False),
        ((("safe", allow_tool()),), "chat-1", True, "safe", "allow", True),
    ],
    ids=["unregistered-no-ticket", "registered-binds-ticket"],
)
async def test_middleware_ticket_binding_matches_registration(
    entries, chat_id, interactive, tool_name, expected_decision, expect_ticket
):
    middleware = permission_adapter(make_permission_service(*entries, chat_id=chat_id, interactive=interactive, source="native"))
    call = make_tool_call(tool_name, {"value": 1}, call_id="tc-1")
    seen = []

    async def handler(**_kwargs):
        seen.append(CURRENT_PERMISSION_TICKET.get())
        yield ToolResponse(state=ToolResultState.SUCCESS)

    events = [item async for item in middleware.on_acting(SimpleNamespace(state=SimpleNamespace(run_id="run-1")), {"tool_call": call}, handler)]
    assert len(events) == 1 and CURRENT_PERMISSION_TICKET.get() is None
    assert events[0].metadata["permission"]["decision"] == expected_decision
    if expect_ticket:
        assert seen[0] is not None and seen[0].matches(call)
    else:
        assert seen == [None]


@pytest.mark.asyncio
async def test_local_path_decision_is_resolved_once_by_generic_service():
    service = make_permission_service(("Read", local_path_tool("file_path", "read")), source="native")
    with local_gate_context(grants=[Grant("/data/project", "read")]):
        outcome = await service.authorize(make_tool_call("Read", {"file_path": "/data/project/a.txt"}, call_id="tc-1"))
    assert outcome.proceed is True and outcome.ticket is not None
    assert outcome.ticket.authorizes_path("/data/project/a.txt", "read")


@pytest.mark.asyncio
async def test_toolkit_dispatch_guard_rejects_calls_without_a_ticket():
    toolkit = OntologyFilteredToolkit()
    toolkit.set_tool_permission_service(make_permission_service(("safe", allow_tool()), source="native"))
    events = [item async for item in toolkit.call_tool(make_tool_call("safe", {}, call_id="tc-1"), SimpleNamespace())]
    assert events[-1].state == ToolResultState.ERROR and "PermissionEnforcementError" in events[-1].content[0].text


@pytest.mark.asyncio
async def test_toolkit_dispatch_guard_does_not_require_ticket_for_unregistered_tool():
    async def brand_new_tool(value: int) -> ToolChunk:
        return ToolChunk(content=[{"type": "text", "text": str(value)}], state=ToolResultState.SUCCESS)

    collector = ToolAssembly()
    collector.append(function_tool(brand_new_tool))
    toolkit = OntologyFilteredToolkit(tools=list(collector))
    toolkit.set_tool_permission_service(make_permission_service(chat_id=None, interactive=False))
    events = [item async for item in toolkit.call_tool(make_tool_call("brand_new_tool", {"value": 7}, call_id="tc-1"), AgentState())]
    assert events[-1].state == ToolResultState.SUCCESS and "PermissionEnforcementError" not in str(events[-1].content)


@pytest.mark.asyncio
async def test_local_command_ticket_carries_os_sandbox_constraints():
    service = make_permission_service(("bash", local_command_tool()), source="native")
    with local_gate_context(grants=[Grant("/data/project", "readwrite")]):
        outcome = await service.authorize(make_tool_call("bash", {"command": "ls"}, call_id="tc-1"))
    assert outcome.proceed is True and outcome.ticket is not None and outcome.ticket.local_command is not None
    assert outcome.ticket.local_command.approval_mode == "ask"
    assert outcome.ticket.local_command.confined is True
    assert "/data/project" in outcome.ticket.local_command.access.writable_roots


@pytest.mark.asyncio
async def test_resolver_failure_is_denied_instead_of_failing_open():
    service = make_permission_service(("bash", local_command_tool()), source="native")
    service.registry._specs["bash"] = replace(  # noqa: SLF001
        service.registry._specs["bash"],  # noqa: SLF001
        resolver=lambda _args, _runtime: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    outcome = await service.authorize(make_tool_call("bash", {"command": "ls"}, call_id="tc-1"))
    assert outcome.proceed is False and outcome.payload["blocked"] is True
    assert "权限声明解析失败" in outcome.payload["error"]
