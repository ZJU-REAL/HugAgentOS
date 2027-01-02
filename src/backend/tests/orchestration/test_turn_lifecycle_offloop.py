"""Turn lifecycle: MCP release on every exit, end frame not held, DB work off the loop."""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from core.agent.turn import main_turn as runner
from core.agent.turn.wrap_up import turn_resources
from core.agent.turn.wrap_up import evolution
from core.agent.turn.memory import retrieval as memory
from core.agent.turn.memory import identity as memory_identity_module
from core.agent.turn.memory import session as memory_session_module
from core.chat.plans import progress as plan_progress
from core.foundation.harness.hooks import HookPaused
from core.agent.mcp.cleanup import close_clients
from tests.orchestration.conftest import drain_background, stub_turn_runtime


class FakeClient:
    """Stands in for an MCP resource: records that its connection was released."""

    def __init__(self, released: list, delay: float = 0.0):
        self.released = released
        self.delay = delay

    async def close(self, abort: bool = False):
        if self.delay:
            await asyncio.sleep(self.delay)
        self.released.append(self)


@pytest.fixture
def turn_env(monkeypatch):
    env = SimpleNamespace(
        clients=[],
        released=[],
        script=[("text_delta", "Answer")],
        stream_error=None,
        hang_after_script=None,
        shutdown_gate=None,
        shutdowns=0,
        loop_thread=threading.get_ident(),
    )

    async def create(request, inputs=None):
        clients = [FakeClient(env.released), FakeClient(env.released)]
        env.clients.extend(clients)
        agent = SimpleNamespace(
            state=SimpleNamespace(ontology_runtime=request.ontology_runtime), model=None
        )
        return agent, clients

    class Adapter:
        def __init__(self, agent, clients):
            self.agent = agent
            self.mcp_clients = clients

        async def stream(self, messages, context, **kwargs):
            for item in env.script:
                yield item
            if env.hang_after_script is not None:
                env.hang_after_script.set()
                await asyncio.Event().wait()
            if env.stream_error is not None:
                raise env.stream_error

        async def shutdown(self):
            if env.shutdown_gate is not None:
                await env.shutdown_gate.wait()
            env.shutdowns += 1
            clients, self.mcp_clients = self.mcp_clients, []
            await close_clients(clients)

        async def aget_usage(self):
            return {}

        def get_context_usage(self, usage):
            return {}

    stub_turn_runtime(monkeypatch, create_agent=create, adapter=Adapter)
    return env


def _context(direct: bool, **extra):
    context = {"user_id": "turn-user", "memory_enabled": False, **extra}
    if direct:
        context["agent_id"] = "turn-agent"
    return context


async def _consume(context, *, until=None):
    stream = runner.astream_chat_workflow(
        session_messages=[{"role": "user", "content": "Question"}],
        user_message="Question",
        context=context,
    )
    events = []
    try:
        async for event in stream:
            events.append(event)
            if until is not None and event.get("type") == until:
                break
    finally:
        await stream.aclose()
    return events


# ── MCP clients are released on every exit, streaming adapter or not ──────────


@pytest.mark.asyncio
@pytest.mark.parametrize("direct", [False, True])
async def test_failure_before_streaming_releases_mcp_clients(turn_env, monkeypatch, direct):
    async def broken_identity(*_args, **_kwargs):
        raise RuntimeError("identity store down")

    monkeypatch.setattr(memory_identity_module, "build_user_identity_block", broken_identity)

    with pytest.raises(RuntimeError, match="identity store down"):
        await _consume(_context(direct))

    assert turn_env.clients and turn_env.released == turn_env.clients


@pytest.mark.asyncio
@pytest.mark.parametrize("direct", [False, True])
async def test_cancel_during_memory_injection_releases_mcp_clients(turn_env, monkeypatch, direct):
    entered = asyncio.Event()

    async def blocked_memory(*_args, **_kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(memory_session_module, "resolve_session_memory", blocked_memory)

    consumer = asyncio.create_task(_consume(_context(direct)))
    await asyncio.wait_for(entered.wait(), 2)
    consumer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await consumer

    assert turn_env.clients and turn_env.released == turn_env.clients


# ── A hook pause is never swallowed behind partial text ───────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("direct", [False, True])
async def test_hook_pause_after_partial_text_reaches_the_worker(turn_env, direct):
    turn_env.script = [("text_delta", "我先查一下")]
    turn_env.stream_error = HookPaused("tool needs approval")

    with pytest.raises(HookPaused):
        await _consume(_context(direct))

    assert turn_env.released == turn_env.clients


# ── The end frame does not wait for MCP teardown or post-turn work ────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("direct", [False, True])
async def test_turn_ends_without_waiting_for_teardown_or_episode(turn_env, monkeypatch, direct):
    gate = asyncio.Event()
    turn_env.shutdown_gate = gate
    saved, assembled = [], []

    def save(*args, **kwargs):
        saved.append((threading.get_ident(), args, kwargs))

    async def assemble(**kwargs):
        await gate.wait()
        assembled.append(kwargs)

    monkeypatch.setattr(memory, "save_memories_background", save)
    monkeypatch.setattr(evolution, "assemble_episode_after_turn", assemble)
    context = _context(
        direct,
        memory_write_enabled=True,
        message_id="msg-1",
        run_id="run-1",
        chat_id="chat-1",
    )

    events = await asyncio.wait_for(_consume(context), 2)

    assert events[-1]["type"] == "meta"
    # Memory admission is durable before the turn ends, and committed off the loop.
    assert len(saved) == 1
    thread, _args, kwargs = saved[0]
    assert thread != turn_env.loop_thread and kwargs["message_id"] == "msg-1"
    # MCP teardown and Episode assembly do not hold the end of the turn.
    assert turn_env.released == [] and assembled == []
    gate.set()
    await drain_background()
    assert turn_env.shutdowns == 1 and turn_env.released == turn_env.clients
    assert assembled and assembled[0]["message_id"] == "msg-1"
    assert assembled[0]["memory_write_enabled"] is True


# ── Plan bar reads and writes go through worker threads ───────────────────────


@pytest.mark.asyncio
async def test_plan_bar_persistence_runs_off_the_event_loop(turn_env, monkeypatch):
    plan = {
        "title": "Plan",
        "steps": [
            {"title": "one", "status": "completed"},
            {"title": "two", "status": "in_progress"},
        ],
    }
    turn_env.script = [
        (
            "tool_result",
            {
                "name": "update_plan",
                "id": "plan-1",
                "status": "success",
                "metadata": {"plan": plan},
            },
        ),
        ("text_delta", "Done"),
    ]
    calls = []

    def save(chat_id, saved_plan):
        calls.append(("save", threading.get_ident(), saved_plan["steps"][-1]["status"]))

    def settle(chat_id):
        calls.append(("settle", threading.get_ident(), chat_id))

    monkeypatch.setattr(plan_progress, "save_plan_progress", save)
    monkeypatch.setattr(plan_progress, "settle_unless_job_live", settle)

    events = await _consume(_context(False, chat_id="chat-plan"))

    assert [kind for kind, _, _ in calls] == ["save", "save", "settle"]
    assert calls[1][2] == "completed"
    assert all(thread != turn_env.loop_thread for _, thread, _ in calls)
    assert [e["type"] for e in events].count("plan_update") == 2


# ── Independent reads before the first token overlap ──────────────────────────


# ── Stale clients on an intent-route switch close side by side ────────────────


@pytest.mark.asyncio
async def test_mode_switch_close_is_bounded_and_finishes_in_background(monkeypatch):
    monkeypatch.setattr(turn_resources, "_TEARDOWN_GRACE_S", 0.05)
    released = []
    clients = [FakeClient(released), FakeClient(released, delay=0.3)]

    started = time.monotonic()
    await turn_resources.release_agent(SimpleNamespace(mcp_clients=clients))
    assert time.monotonic() - started < 0.25, "a slow close held the reassembly"
    assert len(released) == 1  # the quick lease is back before reassembly
    await asyncio.sleep(0.4)
    assert len(released) == 2
