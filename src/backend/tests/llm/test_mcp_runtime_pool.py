"""Run handles, the shared STDIO pool, call admission and result shaping over real SDK transports."""

import asyncio
import time
from typing import Any, Dict

import pytest
from core.agent.mcp import chat_sessions
from core.agent.mcp.lifetime import discover
from core.agent.mcp.tools import queue_progress
from mcp import types
from mcp.server.mcpserver import Context, MCPServer
from mcp.shared.exceptions import MCPError
from tests.llm.mcp_test_support import (
    by_name,
    connected,
    http_cfg,
    probe_server,
    run_binding,
    state_of,
    stdio_server,
    texts,
)


def _effects_server(calls):
    server = MCPServer("effects")
    read_only = server.tool(annotations={"readOnlyHint": True})

    @read_only
    async def look(seconds: float = 0) -> str:
        await asyncio.sleep(seconds)
        return "seen"

    @server.tool()
    async def write(key: str, seconds: float = 0) -> str:
        calls.append(key)
        await asyncio.sleep(seconds)
        return "written " + key

    @read_only
    async def reject() -> str:
        raise MCPError(code=-32602, message="bad request")

    @read_only
    def typed(text: str) -> Dict[str, Any]:
        return {"text": text}

    @read_only
    async def structured_only() -> types.CallToolResult:
        return types.CallToolResult(content=[], structured_content={"answer": 42})

    @read_only
    async def described() -> types.CallToolResult:
        content = [types.TextContent(text="see data")]
        return types.CallToolResult(content=content, structured_content={"answer": 42})

    @read_only
    async def steps(ctx: Context) -> str:
        for step in range(1, 6):
            await ctx.report_progress(step, 5, f"step {step}")
        return "stepped"

    return server


@pytest.fixture
async def effects():
    calls = []
    async with probe_server(_effects_server(calls), json_response=False) as (url, _):
        yield url, calls


async def test_request_failures_become_results_and_keep_the_session(effects):
    async with connected("effects", http_cfg(effects[0], execution_timeout=0.5)) as resource:
        tools = by_name(resource)
        timed_out = await tools["look"](seconds=2)
        assert state_of(timed_out) == "error" and "outcome_unknown" not in timed_out.metadata
        assert state_of(await tools["reject"]()) == "error"
        assert not resource.session.failed
        assert texts(await tools["look"]()) == ["seen"]


async def test_write_with_unknown_outcome_is_never_replayed_in_the_same_run(effects):
    url, calls = effects
    cfg = http_cfg(url, execution_timeout=0.5)
    async with connected("effects", cfg) as resource:
        write = by_name(resource)["write"]
        for _ in range(2):
            assert (await write(key="a", seconds=2)).metadata["outcome_unknown"] is True
            assert calls == ["a"]
        assert texts(await write(key="b")) == ["written b"]
    # A new run decides for itself.
    async with connected("effects", cfg) as later:
        assert texts(await by_name(later)["write"](key="a")) == ["written a"]


async def test_read_only_calls_overlap_while_writes_run_alone(effects):
    async with connected("effects", http_cfg(effects[0])) as resource:
        look, write = by_name(resource)["look"], by_name(resource)["write"]
        assert look.is_concurrency_safe and not write.is_concurrency_safe
        started = time.monotonic()
        await asyncio.gather(*(look(seconds=0.4) for _ in range(4)))
        assert time.monotonic() - started < 1.0
        started = time.monotonic()
        await asyncio.gather(*(write(key=str(i), seconds=0.3) for i in range(3)))
        assert time.monotonic() - started >= 0.85


async def test_structured_output_reaches_the_model_once(effects):
    async with connected("effects", http_cfg(effects[0])) as resource:
        tools = by_name(resource)
        typed = await tools["typed"](text="x")
        assert len(texts(typed)) == 1 and "structuredContent" not in typed.metadata["mcp"]
        assert texts(await tools["structured_only"]()) == ['{"answer":42}']
        assert texts(await tools["look"]()) == ["seen"]
        # Text that does not carry the structured value keeps it for the model.
        assert texts(await tools["described"]()) == ["see data", '{"answer":42}']


async def test_progress_keeps_the_newest_event_per_call(effects):
    queue = []
    for step in range(3):
        queue_progress(queue, {"tool_id": "a", "progress": step})
    queue_progress(queue, {"tool_id": "b", "progress": 9})
    assert queue == [{"tool_id": "a", "progress": 2}, {"tool_id": "b", "progress": 9}]

    run = run_binding()
    async with connected("effects", http_cfg(effects[0]), interactions=run) as resource:
        await by_name(resource)["steps"]()
    [event] = run.agent.state.pending_mcp_progress
    assert event["progress"] == 5


_ASK = """from mcp import types
@s.tool(annotations={'readOnlyHint': True})
async def ask(ctx: Context) -> str | types.InputRequiredResult:
    if ctx.input_responses:
        return ctx.input_responses['q'].content.text
    message = types.SamplingMessage(role='user', content=types.TextContent(text='who?'))
    params = types.CreateMessageRequestParams(messages=[message], max_tokens=10)
    return types.InputRequiredResult(input_requests={'q': types.CreateMessageRequest(params=params)})
"""


async def test_concurrent_runs_share_one_process_and_each_answers_its_own_requests(tmp_path):
    cfg = stdio_server(tmp_path, _ASK, "pool")
    scope = ("pool-user", "pool-chat", "")
    runs = [
        await asyncio.wait_for(
            discover("pool", cfg, interactions=run_binding(name), scope=scope), 10
        )
        for name in ("first-run", "second-run")
    ]
    try:
        assert runs[0].session is runs[1].session
        for run in runs:
            run.interactions.agent.toolkit = None
        answers = await asyncio.gather(*(run.tools[0]() for run in runs))
        assert [texts(a) for a in answers] == [["first-run"], ["second-run"]]
    finally:
        for run in runs:
            await run.close()
        await chat_sessions.close_chat()


async def test_idle_sessions_make_room_and_only_held_sessions_count_against_capacity(
    tmp_path, monkeypatch
):
    cfg = stdio_server(tmp_path, "@s.tool()\ndef ping() -> str: return 'pong'", "pool")
    monkeypatch.setattr(chat_sessions, "MAX_USER_SESSIONS", 2)

    def scope(chat):
        return ("cap-user", chat, "")

    try:
        for chat in ("a", "b", "c", "d"):
            async with connected("pool", cfg, scope=scope(chat)) as resource:
                assert texts(await resource.tools[0]()) == ["pong"]
            assert sum(k[0] == "cap-user" for k in chat_sessions._entries) <= 2
        async with (
            connected("pool", cfg, scope=scope("held-0")),
            connected("pool", cfg, scope=scope("held-1")),
        ):
            with pytest.raises(RuntimeError, match="capacity"):
                await discover("pool", cfg, scope=scope("one-too-many"))
    finally:
        await chat_sessions.close_chat()
    assert not chat_sessions._entries
