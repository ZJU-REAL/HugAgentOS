"""A user steer cancels a tool that is already running."""
import asyncio
from types import SimpleNamespace

import pytest
from agentscope.message import ToolCallBlock, ToolResultState
from agentscope.tool._response import ToolChunk, ToolResponse

from core.chat import steer as chat_steer_service
from core.infra import change_signal
from core.chat.steer_hook import SteeringHook
from core.chat.steer_queue import SteerQueue
from core.db.models import ChatSteerQueueItem, ToolEffectLedger
from core.llm.runtime.state import AgentRuntimeState
from core.llm.runtime.tool_interrupt import TOOL_INTERRUPTED_NOTICE, interruptible
from tests.orchestration.hook_support import durable_adapter, make_adapter
from tests.orchestration.tool_effect_support import effect_env  # noqa: F401


class _Queue:
    """The steer queue as the hook's gate sees it: seconds until a steer is
    claimable (``None``: none waits). Counts every look."""

    def __init__(self, delay=None):
        self.delay = delay
        self.looks = 0

    async def __call__(self, run_id: str):
        assert run_id == "r1"
        self.looks += 1
        return self.delay


@pytest.fixture(autouse=True)
def _in_process_signal(monkeypatch):
    monkeypatch.setattr(change_signal, "redis_configured", lambda: False)


def _hook(queue, **kwargs):
    return SteeringHook(claimable_in=queue, **kwargs)


def _call(name="slow_tool", call_id="call-1"):
    return {"tool_call": ToolCallBlock(id=call_id, name=name, input="{}")}


@pytest.mark.asyncio
async def test_steer_cancels_running_tool_and_marks_context_interrupted(monkeypatch):
    delivery = {"steer_id": "s1", "message": "直接用 oss 导出"}
    taken = []

    async def take_pending_steer(run_id: str):
        taken.append(run_id)
        return delivery

    monkeypatch.setattr(chat_steer_service, "take_pending_steer", take_pending_steer)
    queue = _Queue()
    hook = _hook(queue)
    adapter = make_adapter(*hook.specs())
    adapter.tool_interrupt = hook
    agent = SimpleNamespace(state=SimpleNamespace(run_id="r1", context=[], steer_delivery=None))
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def tool_handler(**_kwargs):
        started.set()
        yield ToolChunk(content=[], state=ToolResultState.RUNNING)
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        yield ToolResponse(content=[], state=ToolResultState.SUCCESS)

    # Nothing is queued at admission; the steer is accepted while the tool runs.
    acting = asyncio.ensure_future(_collect(adapter.on_acting(agent, _call(), tool_handler)))
    await asyncio.wait_for(started.wait(), timeout=5)
    queue.delay = 0
    change_signal.announce(change_signal.steer_key("r1"))
    results = await asyncio.wait_for(acting, timeout=5)

    assert started.is_set() and cancelled.is_set()
    assert results[-1].state == ToolResultState.INTERRUPTED
    assert TOOL_INTERRUPTED_NOTICE in results[-1].content[0].text
    # Admission looked once; the running tool looked only after the announcement.
    assert queue.looks == 2

    async def model_handler(**_kwargs):
        yield "model-started"

    assert [e async for e in adapter.on_reasoning(agent, {}, model_handler)] == ["model-started"]
    assert taken == ["r1"]
    text = agent.state.context[-1].content[0].text
    assert "直接用 oss 导出" in text
    assert "不要继续已经被中止的旧工具调用" in text


async def _collect(stream):
    return [item async for item in stream]


@pytest.mark.asyncio
async def test_tool_that_finishes_first_is_not_interrupted():
    queue = _Queue()
    hook = _hook(queue)
    adapter = make_adapter(*hook.specs())
    adapter.tool_interrupt = hook
    agent = SimpleNamespace(state=SimpleNamespace(run_id="r1", context=[], steer_delivery=None))

    async def tool_handler(**_kwargs):
        await asyncio.sleep(0.05)
        yield ToolChunk(content=[], state=ToolResultState.RUNNING)
        yield ToolResponse(content=[], state=ToolResultState.SUCCESS)

    results = await _collect(adapter.on_acting(agent, _call(), tool_handler))
    assert [r.state for r in results] == [ToolResultState.RUNNING, ToolResultState.SUCCESS]
    # One look at admission; none while the tool ran.
    assert queue.looks == 1


async def _none(_run_id):
    return None


@pytest.mark.asyncio
async def test_policy_without_tool_interrupt_lets_running_tool_finish():
    hook = _hook(_Queue(0), interrupt_tools=False)
    adapter = make_adapter(*hook.specs())
    # Same wiring rule as the middleware stack: no interrupt when the policy opts out.
    adapter.tool_interrupt = hook
    agent = SimpleNamespace(state=SimpleNamespace(run_id="r1", context=[], steer_delivery=None))

    async def tool_handler(**_kwargs):
        await asyncio.sleep(0.1)
        yield ToolResponse(content=[], state=ToolResultState.SUCCESS)

    results = await _collect(adapter.on_acting(agent, _call(), tool_handler))
    assert results[-1].state == ToolResultState.SUCCESS


@pytest.mark.asyncio
async def test_broken_waiter_never_fails_the_tool():
    async def broken():
        raise RuntimeError("db down")

    async def stream():
        await asyncio.sleep(0.02)
        yield "done"

    assert [i async for i in interruptible(stream, broken)] == ["done"]


@pytest.mark.asyncio
async def test_tool_failure_still_propagates_through_interruptible():
    async def never():
        await asyncio.sleep(30)

    async def stream():
        yield "chunk"
        raise ValueError("tool failed")

    seen = []
    with pytest.raises(ValueError):
        async for item in interruptible(stream, never):
            seen.append(item)
    assert seen == ["chunk"]


@pytest.mark.asyncio
async def test_durable_tool_interrupt_commits_a_terminal_failure(effect_env):  # noqa: F811
    sessions, make_run = effect_env
    make_run("r1")
    hook = _hook(_Queue(0))
    hook.poll = _none
    adapter = durable_adapter(sessions)
    for spec in hook.specs():
        adapter.bus.register(spec)
    adapter.tool_interrupt = hook
    state = AgentRuntimeState(run_id="r1", journal_owner="worker")
    cancelled = asyncio.Event()

    async def tool_handler(**_kwargs):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        yield ToolResponse(content=[], state=ToolResultState.SUCCESS)

    results = await asyncio.wait_for(
        _collect(adapter.on_acting(SimpleNamespace(state=state), _call("Bash"), tool_handler)),
        timeout=5,
    )
    assert cancelled.is_set()
    assert results[-1].state == ToolResultState.INTERRUPTED
    with sessions() as db:
        events = [
            e.event_type
            for e in db.query(ToolEffectLedger).order_by(ToolEffectLedger.event_id)
        ]
    assert events == ["intent", "failure"]


@pytest.mark.asyncio
async def test_durable_reconcile_tool_is_never_interrupted(effect_env):  # noqa: F811
    sessions, make_run = effect_env
    make_run("r1")
    hook = _hook(_Queue(0))
    hook.poll = _none
    adapter = durable_adapter(sessions)
    adapter.tool_interrupt = hook
    state = AgentRuntimeState(run_id="r1", journal_owner="worker")

    async def tool_handler(**_kwargs):
        await asyncio.sleep(0.1)
        yield ToolResponse(content=[], state=ToolResultState.SUCCESS)

    results = await _collect(
        adapter.on_acting(
            SimpleNamespace(state=state), _call("delete_scheduled_task"), tool_handler
        )
    )
    assert results[-1].state == ToolResultState.SUCCESS


def test_claimable_in_sees_only_waiting_steers(effect_env):  # noqa: F811
    sessions, make_run = effect_env
    make_run("r1")
    queue = SteerQueue(sessions)
    assert queue.claimable_in("r1") is None
    queue.accept(
        target_run_id="r1", chat_id="chat-1", user_id="user-1",
        steer_id="s1", message="换方案", delivery_mode="steer",
    )
    assert queue.claimable_in("r1") == 0
    assert queue.claim_next("r1", owner="w") is not None
    # Leased by this run: nothing claimable until that lease runs out.
    assert queue.claimable_in("r1") > 0
    queue.accept(
        target_run_id="r1", chat_id="chat-1", user_id="user-1",
        steer_id="s2", message="下一轮再说", delivery_mode="next_run",
    )
    assert queue.claimable_in("r1") > 0
    with sessions() as db:
        assert db.query(ChatSteerQueueItem).count() == 2


def test_claimable_in_reports_when_a_foreign_lease_lapses(effect_env):  # noqa: F811
    from datetime import timedelta

    sessions, make_run = effect_env
    make_run("r1")
    now = [None]
    queue = SteerQueue(sessions)
    assert queue.claimable_in("r1") is None
    queue.accept(target_run_id="r1", chat_id="chat-1", user_id="user-1",
                 steer_id="s1", message="换方案")
    assert queue.claimable_in("r1") == 0
    claimed = queue.claim_next("r1", owner="dead-worker", lease_seconds=60)
    left = queue.claimable_in("r1")
    assert claimed is not None and 50 < left <= 60
    # Once that lease has run out the steer is claimable again, as claim_next sees it.
    now[0] = claimed.lease_expires_at + timedelta(seconds=1)
    later = SteerQueue(sessions, clock=lambda: now[0])
    assert later.claimable_in("r1") == 0
    assert later.claim_next("r1", owner="w2") is not None


def test_accept_announces_steers_only(effect_env, monkeypatch):  # noqa: F811
    sessions, make_run = effect_env
    make_run("r1")
    announced = []
    monkeypatch.setattr(change_signal, "announce", announced.append)
    queue = SteerQueue(sessions)
    queue.accept(target_run_id="r1", chat_id="chat-1", user_id="user-1",
                 steer_id="s1", message="换方案")
    queue.accept(target_run_id="r1", chat_id="chat-1", user_id="user-1",
                 steer_id="f1", message="之后再说", delivery_mode="follow_up")
    # A retried request (same steer_id) announces again: its first announcement may be lost.
    queue.accept(target_run_id="r1", chat_id="chat-1", user_id="user-1",
                 steer_id="s1", message="换方案")
    assert announced == ["steer:r1", "steer:r1"]


@pytest.mark.asyncio
async def test_default_accept_wakes_the_watching_run(effect_env):  # noqa: F811
    sessions, make_run = effect_env
    make_run("r1")
    signal = change_signal.watch(change_signal.steer_key("r1"))
    seen = signal.version
    waiter = asyncio.ensure_future(signal.wait(seen))
    await asyncio.sleep(0)
    # Accepted from a worker thread, as put_pending_steer does through run_db.
    await asyncio.to_thread(
        SteerQueue(sessions).accept, target_run_id="r1", chat_id="chat-1",
        user_id="user-1", steer_id="s1", message="换方案")
    await asyncio.wait_for(waiter, timeout=5)
    assert signal.version == seen + 1


@pytest.mark.asyncio
async def test_run_without_steers_looks_once_for_all_boundaries(monkeypatch):
    taken = []

    async def take_pending_steer(run_id):
        taken.append(run_id)
        return None

    monkeypatch.setattr(chat_steer_service, "take_pending_steer", take_pending_steer)
    queue = _Queue()
    hook = _hook(queue)
    adapter = make_adapter(*hook.specs())
    adapter.tool_interrupt = hook
    agent = SimpleNamespace(state=SimpleNamespace(run_id="r1", context=[], steer_delivery=None))

    async def tool_handler(**_kwargs):
        await asyncio.sleep(0.05)
        yield ToolResponse(content=[], state=ToolResultState.SUCCESS)

    async def model_handler(**_kwargs):
        yield "model"

    for step in range(5):
        [e async for e in adapter.on_reasoning(agent, {}, model_handler)]
        calls = [adapter.on_acting(agent, _call(call_id=f"c{step}-{i}"), tool_handler) for i in range(3)]
        results = await asyncio.gather(*(_collect(c) for c in calls))
        assert all(r[-1].state == ToolResultState.SUCCESS for r in results)

    # 5 model calls and 15 tool calls: one look at the first boundary, no claim.
    assert queue.looks == 1
    assert taken == []


@pytest.mark.asyncio
async def test_steer_cancelled_before_the_look_does_not_interrupt(monkeypatch):
    queue = _Queue()
    hook = _hook(queue)
    adapter = make_adapter(*hook.specs())
    adapter.tool_interrupt = hook
    agent = SimpleNamespace(state=SimpleNamespace(run_id="r1", context=[], steer_delivery=None))
    started, release = asyncio.Event(), asyncio.Event()

    async def tool_handler(**_kwargs):
        started.set()
        await release.wait()
        yield ToolResponse(content=[], state=ToolResultState.SUCCESS)

    acting = asyncio.ensure_future(_collect(adapter.on_acting(agent, _call(), tool_handler)))
    await asyncio.wait_for(started.wait(), timeout=5)
    change_signal.announce(change_signal.steer_key("r1"))  # accepted, then withdrawn before the hook looked
    for _ in range(20):
        if queue.looks == 2:
            break
        await asyncio.sleep(0.01)
    assert queue.looks == 2
    release.set()
    results = await asyncio.wait_for(acting, timeout=5)
    assert results[-1].state == ToolResultState.SUCCESS


@pytest.mark.asyncio
async def test_running_tool_is_interrupted_when_a_dead_claimers_lease_lapses():
    queue = _Queue(0.05)  # another (dead) worker holds the steer for 50 ms more
    hook = _hook(queue)
    agent_state = SimpleNamespace(run_id="r1", context=[], steer_delivery=None)
    adapter = make_adapter(*hook.specs())
    adapter.tool_interrupt = hook

    async def tool_handler(**_kwargs):
        queue.delay = 0  # from now on the lapsed lease reads as claimable
        await asyncio.sleep(30)
        yield ToolResponse(content=[], state=ToolResultState.SUCCESS)

    hook.poll = _none  # admission saw the foreign lease; take it from the waiter
    await hook._gate_for("r1").ready()
    results = await asyncio.wait_for(
        _collect(adapter.on_acting(SimpleNamespace(state=agent_state), _call(), tool_handler)), timeout=5)
    assert results[-1].state == ToolResultState.INTERRUPTED
    assert queue.looks == 2


@pytest.mark.asyncio
async def test_failing_look_never_fails_the_tool_and_does_not_spin():
    class _Broken:
        looks = 0

        async def __call__(self, _run_id):
            self.looks += 1
            raise RuntimeError("db down")

    broken = _Broken()
    hook = SteeringHook(claimable_in=broken)

    async def stream():
        await asyncio.sleep(0.1)
        yield "done"

    assert [i async for i in interruptible(stream, lambda: hook.wait_for_steer("r1"))] == ["done"]
    assert broken.looks == 1
