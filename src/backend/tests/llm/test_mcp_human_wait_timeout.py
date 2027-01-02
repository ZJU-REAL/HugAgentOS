"""Human waits do not consume the active MCP invocation budget."""

import asyncio
import json
import uuid
from contextlib import asynccontextmanager

import pytest
from core.agent.interaction import user_questions as uq
from mcp import types
from mcp.server.mcpserver import Context, MCPServer
from starlette.applications import Starlette
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route
from tests.llm.conftest import pending_on, running
from tests.llm.mcp_test_support import (
    by_kind,
    connected,
    http_cfg,
    probe_server,
    run_binding,
    serve_app,
)

pytestmark = pytest.mark.usefixtures("local_interactions")

_FORM = {
    "type": "object",
    "properties": {"color": {"type": "string"}},
    "required": ["color"],
}


def question_server():
    server = MCPServer("human-budget")

    @server.tool()
    async def choose(
        ctx: Context, before: float = 0, after: float = 0, questions: int = 1
    ) -> str | types.InputRequiredResult:
        if ctx.input_responses:
            await asyncio.sleep(after)
            answer = ctx.input_responses["choice"]
            return answer.action + ":" + str((answer.content or {}).get("color", ""))
        await asyncio.sleep(before)
        params = types.ElicitRequestFormParams(message="Choose a color", requested_schema=_FORM)
        asked = ("choice", "second")[:questions]
        return types.InputRequiredResult(
            input_requests={key: types.ElicitRequest(params=params) for key in asked}
        )

    return server


@asynccontextmanager
async def asking(cfg):
    """A connected server whose questions go to a fresh chat; yields the chat and its resource."""
    chat = "mcp-wait-" + uuid.uuid4().hex
    async with connected("human", cfg, interactions=run_binding(chat=chat)) as resource:
        yield chat, resource


async def answer(chat, question):
    blue = [{"id": "color", "custom": "blue"}]
    assert (await uq.answer_shared(chat, question["request_id"], blue))["ok"]


async def test_answer_after_execution_budget_still_resumes_real_mcp_call():
    async with probe_server(question_server()) as (url, _):
        cfg = http_cfg(url, execution_timeout=0.5, transport_timeout=0.15)
        async with asking(cfg) as (chat, resource):
            async with running(resource.tools[0](after=0.25)) as [task]:
                [question] = await pending_on(uq, chat)
                await asyncio.sleep(0.7)
                assert not task.done(), "Human wait consumed the MCP execution budget"
                await answer(chat, question)
                assert "accept:blue" in str((await asyncio.wait_for(task, 3)).content)
                assert not await uq.get_all_pending_shared(chat)


async def test_answer_resumes_remaining_budget_instead_of_resetting_it():
    async with probe_server(question_server()) as (url, _):
        async with asking(http_cfg(url, execution_timeout=0.8)) as (chat, resource):
            # Each server phase fits the budget alone; their sum must still time out.
            async with running(resource.tools[0](before=0.5, after=0.5)) as [task]:
                [question] = await pending_on(uq, chat)
                await asyncio.sleep(1)
                assert not task.done()
                await answer(chat, question)
                result = await asyncio.wait_for(task, 2)
                assert result.metadata.get("outcome_unknown") is True
                assert "TimeoutError" in str(result.content)


@pytest.mark.parametrize("cancel_call", [False, True])
async def test_cancellation_during_human_wait_cleans_pending_question(cancel_call):
    async with probe_server(question_server()) as (url, _):
        async with asking(http_cfg(url, execution_timeout=0.5)) as (chat, resource):
            async with running(resource.tools[0]()) as [task]:
                [question] = await pending_on(uq, chat)
                if cancel_call:
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await asyncio.wait_for(task, 2)
                else:
                    assert (await uq.cancel_shared(chat, question["request_id"]))["ok"]
                    assert "cancel:" in str((await asyncio.wait_for(task, 2)).content)
                assert not await uq.get_all_pending_shared(chat)


async def test_overlapping_questions_keep_budget_paused_until_last_answer():
    async with probe_server(question_server()) as (url, _):
        async with asking(http_cfg(url, execution_timeout=0.5)) as (chat, resource):
            async with running(resource.tools[0](questions=2)) as [task]:
                for question in await pending_on(uq, chat, 2):
                    await asyncio.sleep(0.7)
                    assert not task.done()
                    await answer(chat, question)
                assert "accept:blue" in str((await asyncio.wait_for(task, 3)).content)


async def test_waiting_call_does_not_pause_another_invocations_budget():
    async with probe_server(question_server()) as (url, _):
        cfg = http_cfg(url, execution_timeout=0.5)
        async with asking(cfg) as (chat, waiting), asking(cfg) as (_, working):
            async with running(waiting.tools[0]()) as [task]:
                [question] = await pending_on(uq, chat)
                result = await asyncio.wait_for(working.tools[0](before=1), 2)
                assert result.metadata.get("outcome_unknown") is True
                assert not task.done()
                await answer(chat, question)
                assert "accept:blue" in str((await asyncio.wait_for(task, 3)).content)


@asynccontextmanager
async def legacy_server():
    """A real pre-2026 peer: it negotiates ``initialize`` and asks back while the
    invocation is outstanding (unlike the modern InputRequiredResult)."""
    messages = asyncio.Queue()
    invocation = {}
    listings = {
        "initialize": {
            "protocolVersion": "2025-11-25",
            "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
            "serverInfo": {"name": "legacy-human-budget", "version": "1"},
        },
        "tools/list": {
            "tools": [{"name": "choose", "inputSchema": {"type": "object", "properties": {}}}]
        },
        "resources/list": {"resources": [{"uri": "test://color", "name": "color"}]},
        "resources/templates/list": {"resourceTemplates": []},
        "prompts/list": {"prompts": [{"name": "color"}]},
    }

    async def stream(request):
        async def events():
            yield "event: endpoint\ndata: /messages/\n\n"
            while True:
                yield "event: message\ndata: " + json.dumps(await messages.get()) + "\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")

    def answered(result):
        text = result["action"] + ":" + result.get("content", {}).get("color", "")
        content = {"type": "text", "text": text}
        return {
            "resources/read": {"contents": [{"uri": "test://color", "text": text}]},
            "prompts/get": {"messages": [{"role": "user", "content": content}]},
            "tools/call": {"content": [content]},
        }[invocation["method"]]

    async def post(request):
        body = await request.json()
        method, ident = body.get("method"), body.get("id")
        reply = {"id": ident, "result": listings.get(method, {})}
        if method == "server/discover":
            reply = {"id": ident, "error": {"code": -32601, "message": "Method not found"}}
        elif method in {"tools/call", "resources/read", "prompts/get"}:
            invocation.update(id=ident, method=method)
            params = {"mode": "form", "message": "Choose a color", "requestedSchema": _FORM}
            reply = {"id": "question", "method": "elicitation/create", "params": params}
        elif method is None and ident == "question":
            reply = {"id": invocation["id"], "result": answered(body["result"])}
        if ident is not None:
            await messages.put({"jsonrpc": "2.0", **reply})
        return Response(status_code=202)

    routes = [Route("/sse", stream), Route("/messages/", post, methods=["POST"])]
    async with serve_app(Starlette(routes=routes)) as base:
        yield base + "/sse"


@pytest.mark.parametrize("kind", ["tool", "resource", "prompt"])
async def test_legacy_sse_request_clock_also_excludes_human_wait(kind):
    async with legacy_server() as url:
        cfg = {"transport": "sse", "url": url, "execution_timeout": 0.5}
        async with asking(cfg) as (chat, resource):
            tool = resource.tools[0] if kind == "tool" else by_kind(resource)[kind]
            async with running(tool()) as [task]:
                [question] = await pending_on(uq, chat)
                await asyncio.sleep(0.7)
                assert not task.done(), "Legacy SDK request timeout interrupted the human wait"
                await answer(chat, question)
                assert "accept:blue" in str((await asyncio.wait_for(task, 3)).content)
