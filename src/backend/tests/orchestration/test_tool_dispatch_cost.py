"""What one durable tool call costs: transactions, and no polling while it runs."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from agentscope.message import TextBlock, ToolCallBlock, ToolResultState
from agentscope.tool._response import ToolChunk, ToolResponse

from core.foundation.infra.time import as_utc
from core.agent.loop.hooks.tool_execution_adapter import DurableToolDispatch
from core.runs.tool_effects.errors import ToolIntentCommitError
from core.runs.tool_effects.journal import ToolEffectJournal
from core.runs.tool_effects.types import ToolCall, ToolExecutionOutcome
from core.foundation.db.models import ToolEffectLease, ToolEffectLedger
from tests.orchestration.tool_effect_support import MutableClock, effect_env  # noqa: F401


def test_execute_decision_holds_a_fresh_claim(effect_env):
    sessions, make_run = effect_env
    make_run("run-claim")
    clock = MutableClock()
    journal = ToolEffectJournal(sessions, clock=clock)
    decision = journal.begin_intent(
        ToolCall(
            run_id="run-claim",
            owner="worker",
            tool_call_id="call-claim",
            tool_name="Read",
            args={"path": "/a"},
        ),
        claim_owner="claim-a",
        recovery_policy="replay_safe",
        lease_seconds=60,
    )
    assert decision.action == "execute"
    with sessions() as db:
        lease = db.get(ToolEffectLease, decision.effect_id)
        assert (lease.run_owner, lease.claim_owner) == ("worker", "claim-a")
        first_expiry = as_utc(lease.lease_expires_at)
    assert first_expiry >= as_utc(clock.now)

    # The same claim asking again is told to execute and gets its lease renewed,
    # as the separate claim transaction used to do.
    clock.advance(30)
    again = journal.begin_intent(
        ToolCall(
            run_id="run-claim",
            owner="worker",
            tool_call_id="call-claim",
            tool_name="Read",
            args={"path": "/a"},
        ),
        claim_owner="claim-a",
        recovery_policy="replay_safe",
        lease_seconds=60,
    )
    assert again.action == "execute" and again.effect_id == decision.effect_id
    with sessions() as db:
        assert as_utc(db.get(ToolEffectLease, decision.effect_id).lease_expires_at) > first_expiry


def test_admission_refuses_a_run_whose_lease_is_lost(effect_env):
    sessions, make_run = effect_env
    make_run("run-lost")
    clock = MutableClock()
    clock.advance(10_000)
    with pytest.raises(ToolIntentCommitError):
        ToolEffectJournal(sessions, clock=clock).begin_intent(
            ToolCall(
                run_id="run-lost",
                owner="worker",
                tool_call_id="call-lost",
                tool_name="write",
                args={},
            ),
            claim_owner="claim-a",
            recovery_policy="never_replay",
        )
    with sessions() as db:
        assert db.query(ToolEffectLedger).count() == 0


class _InlineGateway:
    """Runs the invocation directly; no ledger, no heartbeat timer."""

    def binding_error(self, message):
        return RuntimeError(message)

    def response_error(self, message):
        return RuntimeError(message)

    async def execute_outcome(self, *, invoke, classify_failure, **_kwargs):
        payload = await invoke()
        return ToolExecutionOutcome(
            payload, "eff_1", "res_1", "error" if classify_failure(payload) else "success", True
        )


def _dispatch():
    dispatch = DurableToolDispatch.__new__(DurableToolDispatch)
    dispatch.gateway = _InlineGateway()
    dispatch.usage_ledger = None
    return dispatch


def _agent():
    return SimpleNamespace(
        state=SimpleNamespace(
            run_id="run-1", journal_owner="worker", user_id="u", chat_id="c", tool_effect_links={}
        )
    )


@pytest.mark.asyncio
async def test_dispatch_streams_chunks_in_order_and_ends_when_the_tool_ends():
    release = asyncio.Event()
    loop = asyncio.get_running_loop()
    # Every timer goes through call_at (call_later delegates to it); count the ones
    # scheduled while the stream runs, so a polling dispatch would show up here.
    timers = []
    real_call_at = loop.call_at

    def counting_call_at(when, callback, *args, **kwargs):
        timers.append(callback)
        return real_call_at(when, callback, *args, **kwargs)

    reached_wait = []

    async def handler(**_kwargs):
        yield ToolChunk(content=[TextBlock(type="text", text="a")])
        yield ToolChunk(content=[TextBlock(type="text", text="b")])
        reached_wait.append(True)
        await release.wait()
        yield ToolResponse(content=[TextBlock(type="text", text="done")], state=ToolResultState.SUCCESS)

    call = ToolCallBlock(id="call-1", name="probe", input='{"x": 1}')
    seen = []

    async def consume():
        async for item in _dispatch().stream(_agent(), {"tool_call": call}, handler):
            seen.append(item)

    loop.call_at = counting_call_at
    try:
        consumer = asyncio.create_task(consume())
        for _ in range(20):
            await asyncio.sleep(0)
    finally:
        del loop.call_at
    assert [c.content[0].text for c in seen] == ["a", "b"]
    # Waiting on the tool scheduled no timer at all.
    assert reached_wait == [True] and timers == []
    release.set()
    await asyncio.wait_for(consumer, timeout=5)

    assert [type(item).__name__ for item in seen] == ["ToolChunk", "ToolChunk", "ToolResponse"]
    assert seen[-1].content[0].text == "done"
    assert seen[-1].metadata["effect_id"] == "eff_1"


@pytest.mark.asyncio
async def test_closing_the_stream_cancels_the_running_tool():
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def handler(**_kwargs):
        yield ToolChunk(content=[TextBlock(type="text", text="a")])
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        yield ToolResponse(content=[])

    call = ToolCallBlock(id="call-2", name="probe", input="{}")
    stream = _dispatch().stream(_agent(), {"tool_call": call}, handler)
    first = await stream.__anext__()
    assert first.content[0].text == "a"
    await asyncio.wait_for(started.wait(), timeout=5)
    await stream.aclose()
    assert cancelled.is_set()
