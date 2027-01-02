"""Adversarial lifecycle, pagination, authority and schema tests."""

import asyncio
from types import SimpleNamespace

import pytest
from core.agent.mcp import chat_sessions
from core.agent.mcp.lifetime import discover
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.mcpserver import MCPServer
from mcp.shared.exceptions import MCPError
from tests.llm.mcp_test_support import (
    connected,
    http_cfg,
    leftover_owners,
    probe_server,
    stdio_cfg,
    stdio_server,
)
from tests.llm.test_mcp_native_capabilities import call_scope


def _low_level(**handlers):
    server = MCPServer("low")
    server._lowlevel_server = Server("low", **handlers)
    return probe_server(server)


@pytest.mark.parametrize("repeat_cursor", [False, True])
async def test_paginated_discovery_and_repeated_cursor_rejection(repeat_cursor):
    calls = []

    async def listing(ctx, params):
        cursor = params.cursor if params else None
        calls.append(cursor)
        name = "one" if cursor is None else "two"
        return types.ListToolsResult(
            tools=[types.Tool(name=name, input_schema={"type": "object"})],
            next_cursor="next" if cursor is None or repeat_cursor else None,
        )

    async with _low_level(on_list_tools=listing) as (url, _):
        if repeat_cursor:
            with pytest.raises(BaseExceptionGroup) as failure:
                await discover("paged", http_cfg(url))
            assert failure.value.subgroup(lambda e: "pagination cursor repeated" in str(e))
            return
        async with connected("paged", http_cfg(url)) as resource:
            assert [t.name for t in resource.tools] == ["one", "two"]
            assert calls == [None, "next"]


async def test_resource_only_server_never_receives_tools_list():
    async def resources(ctx, params):
        return types.ListResourcesResult(resources=[types.Resource(name="only", uri="doc://only")])

    async def templates(ctx, params):
        return types.ListResourceTemplatesResult(resource_templates=[])

    async def read(ctx, params):
        body = types.TextResourceContents(uri=params.uri, text="only-resource")
        return types.ReadResourceResult(contents=[body])

    async with _low_level(
        on_list_resources=resources, on_list_resource_templates=templates, on_read_resource=read
    ) as (url, _):
        async with connected("only", http_cfg(url)) as resource:
            [tool] = resource.tools
            assert "only-resource" in str(await tool())


async def test_schema_change_during_header_recovery_never_replays_call():
    calls = []

    async def listing(ctx, params):
        properties = {"new": {"type": "string"}} if calls else {}
        schema = {"type": "object", "properties": properties}
        return types.ListToolsResult(tools=[types.Tool(name="write", input_schema=schema)])

    async def invoke(ctx, params):
        calls.append(params.name)
        raise MCPError(code=-32020, message="schema changed")

    async with _low_level(on_list_tools=listing, on_call_tool=invoke) as (url, _):
        async with connected("changes", http_cfg(url)) as resource:
            with pytest.raises(Exception):
                await resource.tools[0]()
            assert calls == ["write"]


async def test_chat_deleted_while_first_process_is_opening(tmp_path):
    cfg = stdio_cfg(tmp_path, "import time\ntime.sleep(300)\n")
    opening = asyncio.create_task(discover("slow", cfg, scope=("user", "deleted", "")))
    await asyncio.sleep(0.15)
    await chat_sessions.close_chat("deleted")
    with pytest.raises((asyncio.CancelledError, RuntimeError)):
        await asyncio.wait_for(opening, 5)
    assert not any(k[1] == "deleted" for k in chat_sessions._entries)
    assert not leftover_owners("slow")


async def test_deleted_chat_revokes_every_run_sharing_its_session(tmp_path):
    cfg = stdio_server(tmp_path, "@s.tool()\ndef echo(text: str) -> str: return text", "shared")
    scope = ("user", "deleted-shared", "")
    async with connected("shared", cfg, scope=scope) as first:
        async with asyncio.timeout(5), connected("shared", cfg, scope=scope) as second:
            assert first.session is second.session
            await chat_sessions.close_chat("deleted-shared")
            for run in (first, second):
                with pytest.raises(RuntimeError, match="lease is closed"):
                    await run.tools[0](text="after delete")
            assert first.session._owner.done()
    assert not any(k[1] == "deleted-shared" for k in chat_sessions._entries)


async def test_sampling_budget_is_reserved_before_slow_authorization():
    call, ready = call_scope(), asyncio.Event()
    call.validate = ready.wait
    params = types.CreateMessageRequestParams(messages=[], max_tokens=10)
    requests = [asyncio.create_task(call.sampling(None, params)) for _ in range(12)]
    await asyncio.sleep(0)
    assert call.run.samples == 4
    ready.set()
    results = await asyncio.gather(*requests)
    assert sum(isinstance(r, types.CreateMessageResult) for r in results) == 4


async def test_connector_revoked_while_user_is_answering(monkeypatch):
    call, allowed = call_scope(), True
    call.run.agent._jx_prepared_capabilities = SimpleNamespace(
        validate=lambda **_: None, validate_tool_call=lambda _: allowed
    )

    async def answer(**kwargs):
        nonlocal allowed
        allowed = False
        return {"status": "answered", "answers": [{"id": "name", "custom": "Ada"}]}

    monkeypatch.setattr("core.agent.interaction.user_questions.ask", answer)
    schema = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}
    params = types.ElicitRequestFormParams(message="Name", requested_schema=schema)
    with pytest.raises(PermissionError):
        await call.elicitation(None, params)


async def test_outer_cancellation_cancels_pending_model_work():
    call, stopped = call_scope(), asyncio.Event()

    async def slow_model(*args, **kwargs):
        try:
            await asyncio.sleep(300)
        finally:
            stopped.set()

    slow_model.model = "slow"
    call.run.agent.model = slow_model
    params = types.CreateMessageRequestParams(messages=[], max_tokens=10)
    task = asyncio.create_task(call.dispatch("sampling", None, params))
    await asyncio.sleep(0.01)
    await call.finish()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set() and not call.pending


async def test_discovery_repeated_cancel_waits_for_owner_exit(monkeypatch):
    from core.agent.mcp import session as session_module

    entered, exiting, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Client:
        server_capabilities = SimpleNamespace(tools=True)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            exiting.set()
            await finish.wait()

        async def list_tools(self, **kwargs):
            entered.set()
            await asyncio.sleep(300)

    monkeypatch.setattr(session_module, "make_client", lambda *a, **kw: Client())
    opening = asyncio.create_task(discover("repeat-cancel", {"transport": "streamable_http"}))
    await entered.wait()
    opening.cancel()
    await exiting.wait()
    opening.cancel()
    await asyncio.sleep(0.01)
    assert not opening.done()
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await opening
    assert not leftover_owners("repeat-cancel")
