"""Native modern protocol and business boundaries over real HTTP and STDIO."""

import asyncio

import pytest
from core.agent.mcp import chat_sessions
from core.agent.mcp.lifetime import discover
from mcp import types
from mcp.server.mcpserver import Context, MCPServer
from tests.llm.conftest import pending_on, running
from tests.llm.mcp_test_support import (
    by_kind,
    by_name,
    connected,
    http_cfg,
    probe_server,
    run_binding,
    stdio_server,
    texts,
)


def call_scope():
    """One active outer call of a fresh run binding."""
    return run_binding().open_call()


def _modern_server():
    server = MCPServer("modern")

    def ask(request):
        return types.InputRequiredResult(input_requests={"q": request})

    @server.tool()
    async def sample(ctx: Context) -> str | types.InputRequiredResult:
        if ctx.input_responses:
            return ctx.input_responses["q"].content.text
        message = types.SamplingMessage(role="user", content=types.TextContent(text="Capital?"))
        params = types.CreateMessageRequestParams(messages=[message], max_tokens=10)
        return ask(types.CreateMessageRequest(params=params))

    @server.tool()
    async def form(ctx: Context) -> str | types.InputRequiredResult:
        if ctx.input_responses:
            assert ctx.input_responses["q"].content == {"count": 3, "enabled": True}
            return "accepted"
        properties = {"count": {"type": "integer", "minimum": 1}, "enabled": {"type": "boolean"}}
        schema = {"type": "object", "properties": properties, "required": ["count", "enabled"]}
        params = types.ElicitRequestFormParams(message="Choose", requested_schema=schema)
        return ask(types.ElicitRequest(params=params))

    @server.tool()
    async def linked() -> types.CallToolResult:
        link = types.ResourceLink(name="report", uri="report://one", mime_type="text/plain")
        return types.CallToolResult(content=[types.TextContent(text="description"), link])

    @server.resource("report://one")
    def report() -> str:
        return "resource body"

    @server.resource("report://by-name/{name}")
    def report_template(name: str) -> str:
        return "template " + name

    @server.prompt()
    def summarize(subject: str) -> str:
        return "untrusted prompt " + subject

    return server


@pytest.mark.usefixtures("local_interactions")
async def test_modern_sampling_elicitation_resources_and_prompts():
    from core.agent.interaction import user_questions as uq

    async with probe_server(_modern_server(), json_response=False) as (url, _):
        async with connected("modern", http_cfg(url), interactions=run_binding()) as resource:
            assert resource.session.client.protocol_version == "2026-07-28"
            tools = by_name(resource)
            assert "Paris" in str(await tools["sample"]())
            async with running(tools["form"]()) as [form]:
                [question] = await pending_on(uq, "mcp-chat")
                answers = [
                    {"id": "count", "custom": "3"},
                    {"id": "enabled", "selected": ["option_1"]},
                ]
                assert (await uq.answer_shared("mcp-chat", question["request_id"], answers))["ok"]
                assert "accepted" in str(await form)
            assert "report://one" in str((await tools["linked"]()).content)
            context = by_kind(resource)
            assert "resource body" in str(await context["resource"]())
            assert "template one" in str(await context["resource_template"](name="one"))
            assert "untrusted prompt topic" in str(await context["prompt"](subject="topic"))


async def test_stdio_chat_reuse_isolated_users_stale_lease_and_cancelled_opener(tmp_path):
    cfg = stdio_server(
        tmp_path, "import os\n@s.tool()\ndef pid() -> int: return os.getpid()", "pid"
    )

    def open_for(user="user-one", chat="chat"):
        return connected("pid", cfg, scope=(user, chat, ""))

    async def pid(resource):
        return texts(await resource.tools[0]())

    async with open_for() as first:
        shared = await pid(first)
    async with open_for() as second:
        assert await pid(second) == shared
        with pytest.raises(RuntimeError, match="lease is closed"):
            await pid(first)
        # A concurrent run in the same chat shares the live process instead of waiting.
        async with asyncio.timeout(5), open_for() as concurrent:
            assert await pid(concurrent) == shared
        assert await pid(second) == shared
        # A run cancelled while its process opens leaves a parked session, not a leak.
        opener = asyncio.create_task(discover("pid", cfg, scope=("user-one", "other-chat", "")))
        await asyncio.sleep(0.02)
        opener.cancel()
        with pytest.raises(asyncio.CancelledError):
            await opener
        async with open_for(chat="other-chat"):
            assert sum(k[1] == "other-chat" for k in chat_sessions._entries) == 1
        async with open_for("user-two") as third:
            assert await pid(third) != shared
    await chat_sessions.close_chat()
    assert second.session._owner.done()


async def test_sampling_denies_excessive_or_shared_context():
    call = call_scope()
    params = types.CreateMessageRequestParams(messages=[], max_tokens=5000)
    assert isinstance(await call.sampling(None, params), types.ErrorData)
    params.max_tokens = 10
    params.include_context = "allServers"
    assert isinstance(await call.sampling(None, params), types.ErrorData)
    call.run.interactive = False
    form = types.ElicitRequestFormParams(message="test", requested_schema={"type": "object"})
    assert (await call.elicitation(None, form)).action == "decline"
