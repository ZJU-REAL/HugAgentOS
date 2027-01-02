"""Streaming deltas are merged before they become durable run events."""
import asyncio
from types import SimpleNamespace

import pytest

from core.agent import constants as llm_constants
from core.agent.loop.streaming.delta_coalescer import DeltaCoalescer
from core.agent.loop.streaming.streaming_agent import StreamingAgent


def tool_delta(text, tid="t1"):
    return ("tool_call_delta", {"name": "bash", "id": tid, "delta": text})


def test_first_delta_is_immediate_and_followers_merge_until_due():
    deltas = DeltaCoalescer()
    assert deltas.feed(("text_delta", "a"), now=10.0) == [("text_delta", "a")]
    assert deltas.feed(("text_delta", "b"), now=10.01) == []
    assert deltas.feed(("text_delta", "c"), now=10.02) == []
    assert deltas.deadline() == pytest.approx(10.0 + llm_constants.DELTA_FLUSH_INTERVAL_S)
    assert deltas.flush_due(now=10.03) == []
    assert deltas.flush_due(now=10.06) == [("text_delta", "bc")]
    assert deltas.deadline() is None


def test_character_threshold_flushes_without_waiting(monkeypatch):
    monkeypatch.setattr(llm_constants, "DELTA_FLUSH_CHARS", 4)
    deltas = DeltaCoalescer()
    fed = [deltas.feed(("thinking_delta", text), now=0.0) for text in ("x", "ab", "cd")]
    assert fed == [[("thinking_delta", "x")], [], [("thinking_delta", "abcd")]]


def test_switching_stream_or_any_other_event_flushes_first_in_order():
    deltas = DeltaCoalescer()
    deltas.feed(("thinking_delta", "plan"), now=0.0)
    assert deltas.feed(("thinking_delta", " more"), now=0.01) == []
    # A different stream flushes the buffered one before itself is buffered.
    assert deltas.feed(("text_delta", "answer"), now=0.02) == [("thinking_delta", " more")]
    assert deltas.feed(("tool_call_start", {"id": "t1"}), now=0.03) == [
        ("text_delta", "answer"),
        ("tool_call_start", {"id": "t1"}),
    ]
    deltas.feed(tool_delta('{"a"', "t1"), now=1.0)
    deltas.feed(tool_delta(":1}", "t1"), now=1.01)
    # Parallel tool calls are separate streams.
    assert deltas.feed(tool_delta("{", "t2"), now=1.02) == [tool_delta(":1}", "t1")]
    assert deltas.drain(now=1.03) == [tool_delta("{", "t2")]


def test_empty_deltas_are_dropped_and_reset_discards():
    deltas = DeltaCoalescer()
    assert deltas.feed(("text_delta", ""), now=0.0) == []
    deltas.feed(("text_delta", "a"), now=0.0)
    deltas.feed(("text_delta", "b"), now=0.01)
    deltas.reset()
    assert deltas.drain() == []
    # After a reset the clock is forgotten: the next delta goes out at once.
    assert deltas.feed(("text_delta", "c"), now=0.02) == [("text_delta", "c")]


class TextBlockDeltaEvent:
    def __init__(self, delta):
        self.delta = delta


class ToolCallStartEvent:
    tool_call_id = "t1"
    tool_call_name = "bash"


def _agent(script):
    async def reply_stream(inputs=None):
        async for event in script():
            yield event

    state = SimpleNamespace(
        user_id="u1",
        chat_id="c1",
        apply_request_context=lambda ctx, text: None,
        context=SimpleNamespace(extend=lambda msgs: None),
        pending_mcp_progress=[],
    )
    return SimpleNamespace(state=state, model=None, reply_stream=reply_stream)


@pytest.mark.asyncio
async def test_buffered_text_is_flushed_on_deadline_before_a_tool_and_at_the_end(monkeypatch):
    monkeypatch.setattr(llm_constants, "QUEUE_POLL_INTERVAL_S", 5.0)
    released = asyncio.Event()

    async def script():
        yield TextBlockDeltaEvent("Hel")
        yield TextBlockDeltaEvent("lo")
        await released.wait()
        for delta in " wor", "ld":
            yield TextBlockDeltaEvent(delta)
        yield ToolCallStartEvent()
        for delta in "do", "ne":
            yield TextBlockDeltaEvent(delta)

    stream = StreamingAgent(_agent(script), mcp_clients=[])
    events = stream.stream(session_messages=[], context={"enable_thinking": True})
    assert await anext(events) == ("text_delta", "Hel")
    # "lo" is buffered; it must arrive on its deadline, not after the 5 s poll.
    assert await asyncio.wait_for(anext(events), timeout=1.0) == ("text_delta", "lo")
    released.set()
    rest = [item async for item in events]
    tool = rest.index(("tool_call_start", {"name": "bash", "id": "t1"}))
    assert "".join(text for kind, text in rest[:tool] if kind == "text_delta") == " world"
    assert "".join(text for kind, text in rest[tool:] if kind == "text_delta") == "done"
    assert ("heartbeat", None) not in rest
