"""Delta coalescing and model_progress liveness signals."""
from core.agent import constants as llm_constants

import asyncio
from types import SimpleNamespace

import pytest
from core.agent.loop.streaming.streaming_agent import StreamingAgent


class ToolCallStartEvent:  # noqa: D101 - name-dispatched by map_event
    def __init__(self, tid="t1", name="bash"):
        self.tool_call_id = tid
        self.tool_call_name = name


class ModelCallStartEvent:  # noqa: D101 - name-dispatched by map_event
    pass


class ToolCallDeltaEvent:  # noqa: D101
    def __init__(self, tid="t1", delta="x"):
        self.tool_call_id = tid
        self.delta = delta


class ToolCallEndEvent:  # noqa: D101
    def __init__(self, tid="t1"):
        self.tool_call_id = tid


def _fake_agent(events, silence_s=0.0):
    """Agent that emits ``events``, then stays silent (a hanging model call)."""

    async def reply_stream(inputs=None):
        for ev in events:
            yield ev
        if silence_s:
            await asyncio.sleep(silence_s)

    state = SimpleNamespace(
        user_id="u1",
        chat_id="c1",
        apply_request_context=lambda ctx, text: None,
        context=SimpleNamespace(extend=lambda msgs: None),
        pending_mcp_progress=[],
    )
    return SimpleNamespace(state=state, model=None, reply_stream=reply_stream)


async def _collect(agent):
    sa = StreamingAgent(agent, mcp_clients=[])
    out = []
    async for item in sa.stream(session_messages=[], context={"enable_thinking": True}):
        out.append(item)
    return out


class ToolResultTextDeltaEvent:  # noqa: D101 - accumulated, never forwarded
    def __init__(self, tid="t1", delta="x"):
        self.tool_call_id = tid
        self.delta = delta


@pytest.mark.asyncio
async def test_swallowed_events_emit_model_progress(monkeypatch):
    monkeypatch.setattr(llm_constants, 'MODEL_PROGRESS_MIN_INTERVAL_S', 0.0)
    events = [ToolCallStartEvent()] + [ToolResultTextDeltaEvent() for _ in range(5)]
    out = await _collect(_fake_agent(events))
    types = [t for t, _ in out]
    assert "tool_call_start" in types
    assert types.count("model_progress") == 5


@pytest.mark.asyncio
async def test_burst_of_deltas_is_merged_instead_of_signalling_progress(monkeypatch):
    monkeypatch.setattr(llm_constants, 'MODEL_PROGRESS_MIN_INTERVAL_S', 0.0)
    events = [ToolCallStartEvent()] + [ToolCallDeltaEvent(delta="chunk") for _ in range(5)]
    out = await _collect(_fake_agent(events))
    deltas = [p["delta"] for t, p in out if t == "tool_call_delta"]
    assert "".join(deltas) == "chunk" * 5
    assert len(deltas) < 5
    assert [t for t, _ in out].count("model_progress") == 0


@pytest.mark.asyncio
async def test_tool_arguments_stream_as_bounded_deltas_then_one_final_call(monkeypatch):
    monkeypatch.setattr(llm_constants, 'DELTA_FLUSH_CHARS', 8)
    monkeypatch.setattr(llm_constants, 'DELTA_FLUSH_INTERVAL_S', 999.0)
    events = [
        ToolCallStartEvent(),
        ToolCallDeltaEvent(delta='{"command"'),
        ToolCallDeltaEvent(delta=':"echo ok"}'),
        ToolCallEndEvent(),
    ]
    out = await _collect(_fake_agent(events))

    assert out[0] == ("tool_call_start", {"name": "bash", "id": "t1"})
    deltas = [payload["delta"] for kind, payload in out if kind == "tool_call_delta"]
    assert "".join(deltas) == '{"command":"echo ok"}'
    calls = [payload for kind, payload in out if kind == "tool_call"]
    assert calls == [{"name": "bash", "args": {"command": "echo ok"}, "id": "t1"}]


@pytest.mark.asyncio
async def test_inflight_model_call_silence_emits_model_progress(monkeypatch):
    # A model call in flight (ModelCallStart seen, nothing since — hung/slow LLM
    # endpoint) must surface as model_progress, not heartbeat, so the run
    # inactivity watchdog does not kill a run that is merely waiting on the model.
    monkeypatch.setattr(llm_constants, 'MODEL_PROGRESS_MIN_INTERVAL_S', 0.0)
    monkeypatch.setattr(llm_constants, 'QUEUE_POLL_INTERVAL_S', 0.01)
    out = await _collect(_fake_agent([ModelCallStartEvent()], silence_s=0.1))
    types = [t for t, _ in out]
    assert types.count("model_progress") >= 2
    assert types.count("heartbeat") == 0


@pytest.mark.asyncio
async def test_silence_without_inflight_model_call_stays_heartbeat(monkeypatch):
    # Same silence but no model call in flight (e.g. a tool executing) keeps the
    # historical heartbeat semantics — excluded from watchdog activity.
    monkeypatch.setattr(llm_constants, 'MODEL_PROGRESS_MIN_INTERVAL_S', 0.0)
    monkeypatch.setattr(llm_constants, 'QUEUE_POLL_INTERVAL_S', 0.01)
    out = await _collect(_fake_agent([], silence_s=0.1))
    types = [t for t, _ in out]
    assert types.count("heartbeat") >= 2
    assert types.count("model_progress") == 0


@pytest.mark.asyncio
async def test_user_question_resolved_is_drained_before_immediate_stream_done(monkeypatch):
    """A fast terminal event must not overtake the server-owned resolution."""

    from core.agent.interaction import user_questions

    signal_q = asyncio.Queue()

    async def reply_stream(inputs=None):
        del inputs
        signal_q.put_nowait(
            {"event": "resolved", "request_id": "req-fast", "outcome": "answered"},
        )
        if False:
            yield None

    agent = _fake_agent([])
    agent.reply_stream = reply_stream
    monkeypatch.setattr(user_questions, "get_ui_queue", lambda _chat_id: signal_q)

    out = await _collect(agent)
    assert (
        "user_question_resolved",
        {"event": "resolved", "request_id": "req-fast", "outcome": "answered"},
    ) in out


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_kind", ["close", "shutdown", "cancel"])
async def test_stream_termination_joins_real_producer(exit_kind):
    stopped = asyncio.Event()

    async def reply_stream(inputs=None):
        try:
            yield ToolCallStartEvent()
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.03)
            stopped.set()

    agent = _fake_agent([])
    agent.reply_stream = reply_stream
    sa = StreamingAgent(agent, [])
    stream = sa.stream([], {"enable_thinking": True})
    await anext(stream)
    if exit_kind == "shutdown":
        await sa.shutdown()
    elif exit_kind == "cancel":
        task = asyncio.create_task(anext(stream))
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        await stream.aclose()
    assert stopped.is_set()
    await stream.aclose()
