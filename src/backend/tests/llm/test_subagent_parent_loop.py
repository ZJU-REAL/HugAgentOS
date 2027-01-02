"""A sub-agent runs as a task on the parent's loop, isolated only by an empty context.

Before, every call ran ``asyncio.run`` on a pool thread, so the loop-keyed model
cache, the model HTTP clients and Redis were rebuilt for each call and torn down
after it. These tests pin what replaced that: the parent loop and its clients are
shared and survive the call, while the child still sees none of the parent run's
ContextVars, keeps its own workspace and is stopped by the parent's cancellation,
before a terminal state is reported.
"""

import asyncio
import contextvars
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import core.agent.turn.direct_turn as direct_runtime
import pytest
from core.agent.subagents import dispatch as subagent_tool
from core.agent.subagents import dispatch_log
from core.agent.subagents import stream as _subagent_stream
from core.agent.turn import main_turn as runner
from core.agent.turn.preparation import targets
from tests.llm.conftest import FakeToolkit

_PARENT_ONLY: contextvars.ContextVar[str] = contextvars.ContextVar("parent_only", default="")


@pytest.fixture
def children(monkeypatch):
    """The sub-agent tool over children whose reply is ``children.reply``."""

    async def done():
        pass

    async def factory():
        pass

    control = SimpleNamespace(reply=done, factory=factory, built=0, events=[], clients=[])

    class Child:
        state = SimpleNamespace(context=[])

        async def reply(self, *, inputs):
            await control.reply()
            return SimpleNamespace(get_text_content=lambda: "child done")

        async def reply_stream(self, **kwargs):
            await control.reply()
            if False:
                yield None

    async def create(request):
        control.built += 1
        await control.factory()
        return Child(), control.clients

    control.start_log = AsyncMock(return_value="test-log")
    control.finish_log = AsyncMock()
    log_writer, sessions = dispatch_log.log_writer, subagent_tool.subagent_sessions
    monkeypatch.setattr("core.agent.assembly.create_agent_executor", create)
    monkeypatch.setattr(log_writer, "start_subagent_log", lambda record: control.start_log(record))
    monkeypatch.setattr(log_writer, "finish_subagent_log", control.finish_log)
    monkeypatch.setattr(sessions, "save", AsyncMock(return_value=False))
    monkeypatch.setattr(_subagent_stream, "is_active", lambda chat: control.streaming)
    monkeypatch.setattr(_subagent_stream, "push", lambda chat, event: control.events.append(event))
    control.streaming = False
    toolkit = FakeToolkit()
    worker = {"agent_id": "builtin.worker", "name": "worker"}
    subagent_tool.register_call_subagent(
        toolkit, subagent_tool.SubagentDispatcher({"builtin.worker": worker}, "u", chat_id="c")
    )
    control.call = lambda task="do it": toolkit.fn("builtin.worker", task)
    return control


def _assert_one_cancelled_log(finish):
    finish.assert_awaited_once()
    assert finish.call_args.kwargs["status"] == "cancelled"


async def test_child_shares_parent_loop_and_clients_but_not_its_context(children):
    from core.agent.loop import pinned_files as ws
    from core.agent.loop.model_cache import model_cache_key
    from core.agent.loop.model_cache import process_state as model_state
    from core.models.http_clients import loop_clients

    here = (asyncio.get_running_loop(), threading.get_ident())
    seen = {}

    async def reply():
        seen["where"] = (asyncio.get_running_loop(), threading.get_ident())
        seen["parent_only"] = _PARENT_ONLY.get()
        seen["workspace"] = ws.get_state()
        ws.pin(file_id="child-file", name="report.md")

    children.reply = reply
    # Loop-bound clients the parent already holds: a child call must neither
    # rebuild nor close them.
    model_key, http_key = model_cache_key("parent-loop-sentinel"), ("parent-loop-sentinel",)
    model_state().model_cache[model_key] = sentinel_model = object()
    http_client = SimpleNamespace(aclose=AsyncMock())
    loop_clients()[http_key] = http_client
    parent_workspace = ws.init_state()
    token = _PARENT_ONLY.set("parent value")
    try:
        result = await children.call()
    finally:
        _PARENT_ONLY.reset(token)
        assert loop_clients().pop(http_key) is http_client
        survived = model_state().model_cache.pop(model_key, None)

    assert "child done" in result.content[0].text
    assert seen["where"] == here
    assert seen["parent_only"] == ""  # empty context, as a fresh thread had
    assert seen["workspace"] is not parent_workspace and ws.get_state() is parent_workspace
    assert [item["file_id"] for item in ws.get_pinned()] == ["child-file"]
    http_client.aclose.assert_not_awaited()
    assert survived is sentinel_model


@pytest.mark.parametrize("stage", ["factory", "reply"])
async def test_cancel_stops_child_and_finishes_log_once(children, stage):
    started, stopped = asyncio.Event(), asyncio.Event()

    async def wait_for_cancel():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.05)
            stopped.set()

    setattr(children, stage, wait_for_cancel)
    children.streaming = True
    client = SimpleNamespace(close=AsyncMock())
    children.clients.append(client)
    task = asyncio.create_task(children.call("wait"))
    async with asyncio.timeout(3):
        await started.wait()
        task.cancel()
        await asyncio.sleep(0.01)
        task.cancel()  # repeated cancellation must not interrupt child cleanup
        with pytest.raises(asyncio.CancelledError):
            await task
    assert stopped.is_set()
    assert client.close.await_count == (1 if stage == "reply" else 0)
    _assert_one_cancelled_log(children.finish_log)
    [terminal] = [event for event in children.events if event["sub_type"] == "end"]
    assert terminal["ok"] is False
    running = [t for t in asyncio.all_tasks() if t.get_name().startswith("subagent:")]
    assert all(t.done() for t in running)


@pytest.mark.parametrize("entry", ["tool", "direct"])
async def test_cancel_during_log_creation_waits_then_finishes(children, monkeypatch, entry):
    started, release = asyncio.Event(), asyncio.Event()

    async def start(record):
        started.set()
        await release.wait()
        return record["id"]

    children.start_log = start
    call = children.call("never start")
    if entry == "direct":
        call.close()
        agent = SimpleNamespace(name="test")
        monkeypatch.setattr(targets, "load_direct_user_agent", lambda *args: agent)
        stream = direct_runtime.astream_subagent_direct(
            agent_id="test", session_messages=[], user_message="wait", context={}
        )
        call = anext(stream)
    task = asyncio.ensure_future(call)
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    _assert_one_cancelled_log(children.finish_log)


async def test_public_workflow_close_waits_for_direct_child(monkeypatch):
    stopped = asyncio.Event()

    async def direct(**kwargs):
        try:
            yield {"type": "content", "delta": "first"}
        finally:
            await asyncio.sleep(0.01)
            stopped.set()

    monkeypatch.setattr(direct_runtime, "astream_subagent_direct", direct)
    stream = runner.astream_chat_workflow(
        session_messages=[], user_message="test", context={"agent_id": "test"}
    )
    assert (await anext(stream))["delta"] == "first"
    await stream.aclose()
    assert stopped.is_set()


async def test_mcp_cleanup_survives_repeat_cancel_in_owning_task():
    from core.agent.mcp.cleanup import close_clients

    started, release = asyncio.Event(), asyncio.Event()
    closed = []

    class Client:
        async def close(self):
            started.set()
            await release.wait()
            closed.append((self, asyncio.current_task()))

    clients = [Client(), Client()]
    task = asyncio.create_task(close_clients(clients))
    await started.wait()
    task.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed == [(client, task) for client in clients]


@pytest.fixture
async def slots(monkeypatch):
    """Limit concurrent children per loop, with fresh gates."""

    def limit(count):
        monkeypatch.setattr(subagent_tool, "SUBAGENT_MAX_CONCURRENT", count)

    subagent_tool._concurrency_gates.discard()
    yield limit
    subagent_tool._concurrency_gates.discard()


async def test_concurrent_children_are_bounded_per_loop(children, slots):
    """Dispatches beyond the gate wait, one cancelled there never builds its agent or loses
    a slot, and each finished child admits the next one."""
    slots(2)
    release = asyncio.Event()
    active, peak = 0, 0

    async def reply():
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await release.wait()
        active -= 1

    children.reply = reply
    calls = [asyncio.create_task(children.call(f"t{i}")) for i in range(5)]
    async with asyncio.timeout(2):
        while active < 2:
            await asyncio.sleep(0)
        for _ in range(5):
            await asyncio.sleep(0)
        assert active == children.built == 2  # the other three wait for a slot
        cancelled = calls.pop()
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        release.set()
        results = await asyncio.gather(*calls)
    assert peak == 2 and children.built == 4
    assert all("child done" in r.content[0].text for r in results)


def test_each_loop_gets_its_own_gate():
    """An asyncio.Semaphore binds to one loop, so loops never share a gate."""

    async def gate():
        return subagent_tool._concurrency_gates.get()

    first, second = asyncio.run(gate()), asyncio.run(gate())
    assert first is not second
