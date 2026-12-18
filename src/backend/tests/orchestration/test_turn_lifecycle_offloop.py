"""Turn lifecycle: MCP release on every exit, end frame not held, DB work off the loop."""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from core.agent_runtime import budget, runner, targets, turn_resources
from core.agent_runtime.integrations import evolution, memory, post_turn
from core.agent_runtime.integrations import memory_identity as memory_identity_module
from core.agent_runtime.integrations import memory_session as memory_session_module
from core.capabilities.catalog import resolver as catalog_resolver
from core.chat import plan_progress
from core.chat.compaction import service as compaction_service
from core.harness import log_writer
from core.harness.hooks import HookPaused
from core.infra import background
from core.llm import factory
from core.llm.citations import allocator as allocator_module
from core.llm.mcp.manager import close_clients
from core.llm.runtime import streaming as streaming_module


class FakeClient:
    """Stands in for an MCP resource: records that its connection was released."""

    def __init__(self, released: list, delay: float = 0.0):
        self.released = released
        self.delay = delay

    async def close(self, abort: bool = False):
        if self.delay:
            await asyncio.sleep(self.delay)
        self.released.append(self)


async def _drain_background():
    for _ in range(50):
        pending = [t for t in background.process_state().tasks if not t.done()]
        if not pending:
            return
        await asyncio.wait(pending, timeout=2)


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

    async def empty(*args, **kwargs):
        return ""

    async def session(**kwargs):
        return memory_session_module.SessionMemory(
            chat_id="", scope_user_id="", workspace_id="default", memory_enabled=False
        )

    async def create(**kwargs):
        clients = [FakeClient(env.released), FakeClient(env.released)]
        env.clients.extend(clients)
        agent = SimpleNamespace(
            state=SimpleNamespace(ontology_runtime=kwargs.get("ontology_runtime")), model=None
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

    monkeypatch.setattr(factory, "create_agent_executor", create)
    monkeypatch.setattr(streaming_module, "StreamingAgent", Adapter)
    monkeypatch.setattr(memory_session_module, "open_session_memory", session)
    monkeypatch.setattr(memory_session_module, "resolve_session_memory", empty)
    monkeypatch.setattr(memory_identity_module, "build_user_identity_block", empty)
    monkeypatch.setattr(allocator_module, "anchor_start_for_chat", lambda *_: 0)
    monkeypatch.setattr(targets, "_resolve_mode_spec", lambda *_: None)
    monkeypatch.setattr(targets, "_runtime_visible_subagents", lambda *_: [])
    monkeypatch.setattr(
        targets,
        "_load_direct_user_agent",
        lambda *_: SimpleNamespace(name="Direct", extra_config={}),
    )
    for name in (
        "enabled_skill_ids_from_context",
        "enabled_mcp_ids_from_context",
        "enabled_kb_ids_from_context",
    ):
        monkeypatch.setattr(catalog_resolver, name, lambda *_: [])
    monkeypatch.setattr(budget, "_resolve_agent_model_runtime", lambda *_: ("test", 32000))
    monkeypatch.setattr(budget, "_compaction_budget_inputs", lambda *_: {})
    monkeypatch.setattr(log_writer, "start_subagent_log", empty)
    monkeypatch.setattr(log_writer, "finish_subagent_log", empty)

    async def no_episode(**_kwargs):
        return None

    monkeypatch.setattr(evolution, "assemble_episode_after_turn", no_episode)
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
async def test_pause_in_pre_turn_compaction_releases_mcp_clients(turn_env, monkeypatch):
    async def pausing_compaction(*_args, **_kwargs):
        raise HookPaused("needs approval")

    monkeypatch.setattr(compaction_service, "maybe_run_pre_turn_compaction", pausing_compaction)

    with pytest.raises(HookPaused):
        await _consume(_context(False))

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
    await _drain_background()
    assert turn_env.shutdowns == 1 and turn_env.released == turn_env.clients
    assert assembled and assembled[0]["message_id"] == "msg-1"
    assert assembled[0]["memory_write_enabled"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("direct", [False, True])
async def test_slow_teardown_does_not_hold_a_cancelled_turn(turn_env, monkeypatch, direct):
    monkeypatch.setattr(turn_resources, "_TEARDOWN_GRACE_S", 0.1)
    gate = asyncio.Event()
    turn_env.shutdown_gate = gate
    entered = asyncio.Event()
    turn_env.hang_after_script = entered

    consumer = asyncio.create_task(_consume(_context(direct)))
    await asyncio.wait_for(entered.wait(), 2)
    started = time.monotonic()
    consumer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await consumer
    assert time.monotonic() - started < 1.0
    assert turn_env.released == []

    gate.set()
    await _drain_background()
    assert turn_env.released == turn_env.clients


@pytest.mark.asyncio
async def test_slow_client_close_before_streaming_is_bounded(monkeypatch):
    monkeypatch.setattr(turn_resources, "_TEARDOWN_GRACE_S", 0.1)
    released = []
    turn = SimpleNamespace(
        closed=False, streaming_agent=None, mcp_clients=[FakeClient(released, delay=0.5)]
    )
    started = time.monotonic()
    await turn_resources.close_turn(turn)
    assert time.monotonic() - started < 0.4 and released == []
    await _drain_background()
    assert len(released) == 1


@pytest.mark.asyncio
async def test_episode_database_work_runs_off_the_event_loop(monkeypatch):
    loop_thread = threading.get_ident()
    threads = {}

    def record_episode(**kwargs):
        threads["record"] = threading.get_ident()

    def schedule_if_due():
        threads["due"] = threading.get_ident()

    from core.evolution.cycle import trigger

    monkeypatch.setattr(evolution, "_record_episode", record_episode)
    monkeypatch.setattr(trigger, "schedule_if_due", schedule_if_due)
    monkeypatch.setattr(trigger, "schedule_personal", lambda _user_id: None)

    await evolution.assemble_episode_after_turn(
        message_id="m", run_id="r", chat_id="c", user_id="u", objective="q"
    )

    assert set(threads) == {"record", "due"}
    assert loop_thread not in threads.values()


@pytest.mark.asyncio
async def test_post_turn_skips_episode_when_not_requested(monkeypatch):
    calls = []

    async def assemble(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(evolution, "assemble_episode_after_turn", assemble)
    await post_turn.finish(
        context={"message_id": "m"},
        user_message="q",
        full_response="a",
        agent=None,
        memory_task=None,
        memory_user_id="u",
        workspace_id="default",
        chat_id=None,
        scope_user_id="u",
        write_enabled=False,
        assemble_episode=False,
    )
    await _drain_background()
    assert calls == []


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


def test_settle_unless_job_live_keeps_plan_open_while_a_job_runs(monkeypatch):
    settled = []
    monkeypatch.setattr(plan_progress, "settle_plan_progress", settled.append)

    monkeypatch.setattr(plan_progress, "chat_has_live_job", lambda _chat_id: True)
    plan_progress.settle_unless_job_live("chat-1")
    assert settled == []

    monkeypatch.setattr(plan_progress, "chat_has_live_job", lambda _chat_id: False)
    plan_progress.settle_unless_job_live("chat-1")
    plan_progress.settle_unless_job_live("")
    assert settled == ["chat-1"]


# ── Independent reads before the first token overlap ──────────────────────────


@pytest.mark.asyncio
async def test_memory_snapshot_and_anchor_reads_overlap(turn_env, monkeypatch):
    loop = asyncio.get_running_loop()
    memory_started = threading.Event()
    anchor_started = asyncio.Event()

    def anchor_start(_chat_id):
        loop.call_soon_threadsafe(anchor_started.set)
        assert memory_started.wait(2), "anchor read waited for the memory read"
        return 0

    async def session(**kwargs):
        memory_started.set()
        await asyncio.wait_for(anchor_started.wait(), 2)
        return memory_session_module.SessionMemory(
            chat_id="", scope_user_id="", workspace_id="default", memory_enabled=False
        )

    monkeypatch.setattr(allocator_module, "anchor_start_for_chat", anchor_start)
    monkeypatch.setattr(memory_session_module, "open_session_memory", session)

    events = await _consume(_context(False))
    assert events[-1]["type"] == "meta"


@pytest.mark.asyncio
async def test_subagent_and_route_reads_overlap(turn_env, monkeypatch):
    from core.agent_runtime import intent_routing, prepare_main

    loop = asyncio.get_running_loop()
    route_started = threading.Event()
    visibility_started = asyncio.Event()

    def visibility(_db, _user_id, *, evaluation):
        loop.call_soon_threadsafe(visibility_started.set)
        assert route_started.wait(2), "sub-agent read waited for routing"
        return [], set()

    async def start(_turn):
        route_started.set()
        await asyncio.wait_for(visibility_started.wait(), 2)
        return None

    monkeypatch.setattr(prepare_main, "_load_subagent_visibility", visibility)
    monkeypatch.setattr(intent_routing, "start", start)
    monkeypatch.setattr("core.db.threads._in_session", lambda fn, args, kwargs: fn(None, *args, **kwargs))

    events = await _consume(_context(False))
    assert events[-1]["type"] == "meta"


# ── Stale clients on an intent-route switch close side by side ────────────────


@pytest.mark.asyncio
async def test_stale_clients_close_concurrently():
    released = []
    clients = [FakeClient(released, delay=0.2) for _ in range(3)]

    started = time.monotonic()
    await turn_resources.close_clients_concurrently(clients)
    elapsed = time.monotonic() - started

    assert sorted(map(id, released)) == sorted(map(id, clients))
    assert elapsed < 0.45, f"closes ran one after another ({elapsed:.2f}s)"


@pytest.mark.asyncio
async def test_mode_switch_close_is_bounded_and_finishes_in_background(monkeypatch):
    monkeypatch.setattr(turn_resources, "_TEARDOWN_GRACE_S", 0.05)
    released = []
    clients = [FakeClient(released), FakeClient(released, delay=0.3)]

    started = time.monotonic()
    await turn_resources.close_clients_within_grace(clients)
    assert time.monotonic() - started < 0.25, "a slow close held the reassembly"
    assert len(released) == 1  # the quick lease is back before reassembly
    await asyncio.sleep(0.4)
    assert len(released) == 2


@pytest.mark.asyncio
async def test_close_turn_without_streaming_adapter_is_idempotent():
    released = []
    turn = SimpleNamespace(
        closed=False, streaming_agent=None, mcp_clients=[FakeClient(released)]
    )
    await turn_resources.close_turn(turn)
    await turn_resources.close_turn(turn)
    assert len(released) == 1 and turn.mcp_clients == []
