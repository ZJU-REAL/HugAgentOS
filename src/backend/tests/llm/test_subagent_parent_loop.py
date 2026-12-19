"""A sub-agent runs as a task on the parent's loop, isolated only by an empty context.

Before, every call ran ``asyncio.run`` on a pool thread, so the loop-keyed model
cache, the model HTTP clients and Redis were rebuilt for each call and torn down
after it. These tests pin what replaced that: the parent loop and its clients are
shared and survive the call, while the child still sees none of the parent run's
ContextVars, keeps its own workspace and is stopped by the parent's cancellation.
"""

import asyncio
import contextvars
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.llm.subagents import stream as _subagent_stream, tool as subagent_tool

_PARENT_ONLY: contextvars.ContextVar[str] = contextvars.ContextVar("parent_only", default="")


class _CapturingToolkit:
    def append(self, tool):
        self.call = tool._func


class _Reply:
    def get_text_content(self):
        return "child done"


def _register(monkeypatch, create):
    from core.llm import factory as agent_factory

    monkeypatch.setattr(agent_factory, "create_agent_executor", create)
    monkeypatch.setattr(subagent_tool.log_writer, "start_subagent_log", AsyncMock())
    monkeypatch.setattr(subagent_tool.log_writer, "finish_subagent_log", AsyncMock())
    monkeypatch.setattr(subagent_tool.subagent_sessions, "save", AsyncMock(return_value=False))
    monkeypatch.setattr(_subagent_stream, "is_active", lambda chat: False)
    toolkit = _CapturingToolkit()
    subagent_tool.register_subagent_tool(
        toolkit, [{"agent_id": "builtin.worker", "name": "worker"}], "u", chat_id="c"
    )
    return toolkit


@pytest.mark.asyncio
async def test_child_shares_parent_loop_and_clients_but_not_its_context(monkeypatch):
    from core.llm.runtime import workspace as ws
    from core.llm.runtime.model_cache import model_cache_key, process_state as model_state
    from core.models.chat_models import process_state as http_state

    loop = asyncio.get_running_loop()
    seen = {}

    class Child:
        state = SimpleNamespace(context=[])

        async def reply(self, *, inputs):
            seen["loop"] = asyncio.get_running_loop()
            seen["thread"] = threading.get_ident()
            seen["parent_only"] = _PARENT_ONLY.get()
            seen["child_workspace"] = ws.get_state()
            ws.pin(file_id="child-file", name="report.md")
            return _Reply()

    async def create(**kwargs):
        return Child(), []

    toolkit = _register(monkeypatch, create)

    # Loop-bound clients the parent already holds: a child call must neither
    # rebuild nor close them.
    model_key = model_cache_key("parent-loop-sentinel")
    model_state().model_cache[model_key] = sentinel_model = object()
    http_key = (id(loop), -1.0)
    http_client = SimpleNamespace(aclose=AsyncMock())
    http_state().HTTP_CLIENTS[http_key] = http_client

    parent_workspace = ws.init_state()
    token = _PARENT_ONLY.set("parent value")
    try:
        result = await toolkit.call("builtin.worker", "do it")
    finally:
        _PARENT_ONLY.reset(token)
        http_state().HTTP_CLIENTS.pop(http_key, None)
        survived = model_state().model_cache.pop(model_key, None)

    assert "child done" in result.content[0].text
    assert seen["loop"] is loop and seen["thread"] == threading.get_ident()
    assert seen["parent_only"] == ""  # empty context, as a fresh thread had
    assert seen["child_workspace"] is not parent_workspace
    assert ws.get_state() is parent_workspace
    assert [item["file_id"] for item in ws.get_pinned()] == ["child-file"]
    http_client.aclose.assert_not_awaited()
    assert survived is sentinel_model


@pytest.mark.asyncio
async def test_child_loop_clients_survive_and_are_reused_across_calls(monkeypatch):
    """Two calls see the same cached model object: nothing is released per call."""
    from core.llm.runtime.model_cache import model_cache_key, process_state as model_state

    models = []

    class Child:
        state = SimpleNamespace(context=[])

        async def reply(self, *, inputs):
            key = model_cache_key("child-model")
            models.append(model_state().model_cache.setdefault(key, object()))
            return _Reply()

    async def create(**kwargs):
        return Child(), []

    toolkit = _register(monkeypatch, create)
    try:
        await toolkit.call("builtin.worker", "first")
        await toolkit.call("builtin.worker", "second")
    finally:
        model_state().model_cache.pop(model_cache_key("child-model"), None)
    assert len(models) == 2 and models[0] is models[1]


@pytest.mark.asyncio
async def test_parent_cancellation_stops_child_task(monkeypatch):
    started, stopped = asyncio.Event(), asyncio.Event()
    closed = []

    class Child:
        state = SimpleNamespace(context=[])

        async def reply(self, *, inputs):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

    class Client:
        async def close(self):
            closed.append(True)

    async def create(**kwargs):
        return Child(), [Client()]

    toolkit = _register(monkeypatch, create)
    before = {t for t in asyncio.all_tasks()}
    task = asyncio.create_task(toolkit.call("builtin.worker", "wait"))
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set() and closed == [True]
    leftover = {t for t in asyncio.all_tasks() if t.get_name().startswith("subagent:")} - before
    assert not [t for t in leftover if not t.done()]


@pytest.mark.asyncio
async def test_concurrent_children_are_bounded_per_loop(monkeypatch):
    """The process-wide bound the old 16-thread pool gave is kept as a per-loop gate:
    dispatches beyond it wait, and each finished child admits the next one."""
    monkeypatch.setattr(subagent_tool, "SUBAGENT_MAX_CONCURRENT", 2)
    subagent_tool._concurrency_gates.discard()
    running, peak, entered = [0], [0], asyncio.Event()
    release = asyncio.Event()

    class Child:
        state = SimpleNamespace(context=[])

        async def reply(self, *, inputs):
            running[0] += 1
            peak[0] = max(peak[0], running[0])
            if running[0] == 2:
                entered.set()
            try:
                await release.wait()
            finally:
                running[0] -= 1
            return _Reply()

    async def create(**kwargs):
        return Child(), []

    toolkit = _register(monkeypatch, create)
    try:
        calls = [asyncio.create_task(toolkit.call("builtin.worker", f"t{i}")) for i in range(5)]
        await asyncio.wait_for(entered.wait(), 2)
        for _ in range(5):
            await asyncio.sleep(0)
        assert running[0] == 2  # the other three wait for a slot
        release.set()
        results = await asyncio.wait_for(asyncio.gather(*calls), 2)
    finally:
        subagent_tool._concurrency_gates.discard()
    assert peak[0] == 2
    assert all("child done" in r.content[0].text for r in results)


@pytest.mark.asyncio
async def test_cancelling_a_waiting_child_never_starts_it(monkeypatch):
    """A dispatch cancelled while it waits for a slot never builds its agent,
    and the slot it never took is not lost."""
    monkeypatch.setattr(subagent_tool, "SUBAGENT_MAX_CONCURRENT", 1)
    subagent_tool._concurrency_gates.discard()
    started, release = asyncio.Event(), asyncio.Event()
    built = []

    class Child:
        state = SimpleNamespace(context=[])

        async def reply(self, *, inputs):
            started.set()
            await release.wait()
            return _Reply()

    async def create(**kwargs):
        built.append(True)
        return Child(), []

    toolkit = _register(monkeypatch, create)
    try:
        first = asyncio.create_task(toolkit.call("builtin.worker", "holds the slot"))
        await asyncio.wait_for(started.wait(), 2)
        waiting = asyncio.create_task(toolkit.call("builtin.worker", "queued"))
        for _ in range(5):
            await asyncio.sleep(0)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert len(built) == 1
        release.set()
        await asyncio.wait_for(first, 2)
        third = await asyncio.wait_for(toolkit.call("builtin.worker", "after"), 2)
    finally:
        subagent_tool._concurrency_gates.discard()
    assert "child done" in third.content[0].text and len(built) == 2


def test_each_loop_gets_its_own_gate():
    """An asyncio.Semaphore binds to one loop, so loops never share a gate."""

    async def gate():
        return subagent_tool._concurrency_gates.get()

    first, second = asyncio.run(gate()), asyncio.run(gate())
    assert first is not second
