"""Sub-agent sidebar events reuse the main streaming event mapper."""
from core.llm import constants as llm_constants

from types import SimpleNamespace

import pytest
from core.llm.runtime.streaming import StreamingAgent
from core.llm.subagents.tool import _map_subagent_event, _sub_steps


class TextBlockDeltaEvent:
    def __init__(self, delta):
        self.delta = delta


class ToolCallStartEvent:
    def __init__(self, tid="nested-1", name="bash"):
        self.tool_call_id = tid
        self.tool_call_name = name


class ToolCallDeltaEvent:
    def __init__(self, delta, tid="nested-1"):
        self.tool_call_id = tid
        self.delta = delta


class ToolCallEndEvent:
    def __init__(self, tid="nested-1"):
        self.tool_call_id = tid


async def _map(stream, event):
    return await _map_subagent_event(stream, event)


def _stream():
    agent = SimpleNamespace(model=SimpleNamespace())
    stream = StreamingAgent(agent, mcp_clients=[])
    stream._enable_thinking = True
    return stream


@pytest.mark.asyncio
async def test_subagent_content_streams_before_model_call_end():
    stream = _stream()

    first = await _map(stream, TextBlockDeltaEvent("hello"))
    # Within the flush interval the next delta is merged, not sent on its own.
    second = await _map(stream, TextBlockDeltaEvent(" world"))
    tail = [sub for kind, payload in stream._deltas.drain() for sub in _sub_steps(kind, payload)]

    assert first == [{"sub_type": "content", "delta": "hello"}]
    assert second == []
    assert tail == [{"sub_type": "content", "delta": " world"}]


@pytest.mark.asyncio
async def test_subagent_tool_arguments_use_main_mapper(monkeypatch):
    monkeypatch.setattr(llm_constants, 'DELTA_FLUSH_CHARS', 8)
    monkeypatch.setattr(llm_constants, 'DELTA_FLUSH_INTERVAL_S', 999.0)
    stream = _stream()

    output = await _map(stream, ToolCallStartEvent())
    output += await _map(stream, ToolCallDeltaEvent('{"command"'))
    output += await _map(stream, ToolCallDeltaEvent(':"echo ok"}'))
    output += await _map(stream, ToolCallEndEvent())

    assert [item for item in output if item["sub_type"] == "tool_call"] == [
        {
            "sub_type": "tool_call",
            "tool_id": "nested-1",
            "tool_name": "bash",
            "input": None,
            "status": "running",
        },
        {
            "sub_type": "tool_call",
            "tool_id": "nested-1",
            "tool_name": "bash",
            "input": {"command": "echo ok"},
            "status": "running",
        },
    ]
    deltas = [item["arguments_delta"] for item in output if item["sub_type"] == "tool_call_delta"]
    assert "".join(deltas) == '{"command":"echo ok"}'


def test_thinking_and_content_stay_separate():
    assert _sub_steps("thinking_delta", "reason") == [
        {"sub_type": "thinking", "delta": "reason"},
    ]
    # Answer text is never parsed for inline reasoning tags.
    assert _sub_steps("text_delta", "<think>answer</think>") == [
        {"sub_type": "content", "delta": "<think>answer</think>"},
    ]


@pytest.mark.asyncio
async def test_subagent_deltas_skip_the_event_generator(monkeypatch):
    """One delta per raw token is merged synchronously (feed_delta), without an
    async generator per token; other events still go through the full mapper."""
    stream = _stream()
    generators = []
    original = StreamingAgent._map_event

    def counting(self, ev, **kw):
        generators.append(type(ev).__name__)
        return original(self, ev, **kw)

    monkeypatch.setattr(StreamingAgent, "_map_event", counting)
    assert await _map(stream, TextBlockDeltaEvent("hello")) == [{"sub_type": "content", "delta": "hello"}]
    await _map(stream, ToolCallStartEvent())
    await _map(stream, ToolCallDeltaEvent('{"a"'))
    assert generators == ["ToolCallStartEvent"]
