"""Sub-agent sidebar events reuse the main streaming event mapper."""

from types import SimpleNamespace

import pytest
from core.agent import constants as llm_constants
from core.agent.loop.streaming.streaming_agent import StreamingAgent
from core.agent.subagents.execution import map_subagent_event, sub_steps


def _event(kind, **fields):
    """An event of the framework class ``kind``: the mapper dispatches on the class name."""
    return type(kind, (), fields)()


def _text(delta):
    return _event("TextBlockDeltaEvent", delta=delta)


def _call(stage, **fields):
    return _event(f"ToolCall{stage}Event", tool_call_id="nested-1", **fields)


@pytest.fixture
def stream():
    stream = StreamingAgent(SimpleNamespace(model=SimpleNamespace()), mcp_clients=[])
    stream.show_thinking = True
    return stream


async def test_subagent_content_streams_before_model_call_end(stream):
    assert await map_subagent_event(stream, _text("hello")) == [
        {"sub_type": "content", "delta": "hello"}
    ]
    # Within the flush interval the next delta is merged, not sent on its own.
    assert await map_subagent_event(stream, _text(" world")) == []
    tail = [sub for kind, payload in stream.flush_deltas() for sub in sub_steps(kind, payload)]
    assert tail == [{"sub_type": "content", "delta": " world"}]
    # Answer text is never parsed for inline reasoning tags.
    for kind, sub_type in (("thinking_delta", "thinking"), ("text_delta", "content")):
        assert sub_steps(kind, "<think>a</think>") == [
            {"sub_type": sub_type, "delta": "<think>a</think>"}
        ]


async def test_subagent_tool_arguments_use_main_mapper(stream, monkeypatch):
    """Only non-delta events are awaited; deltas are merged synchronously."""
    monkeypatch.setattr(llm_constants, "DELTA_FLUSH_CHARS", 8)
    monkeypatch.setattr(llm_constants, "DELTA_FLUSH_INTERVAL_S", 999.0)
    awaited, original = [], StreamingAgent.map_event

    def counting(self, event, **kwargs):
        awaited.append(type(event).__name__)
        return original(self, event, **kwargs)

    monkeypatch.setattr(StreamingAgent, "map_event", counting)
    output = []
    for event in (
        _call("Start", tool_call_name="bash"),
        _call("Delta", delta='{"command"'),
        _call("Delta", delta=':"echo ok"}'),
        _call("End"),
    ):
        output += await map_subagent_event(stream, event)
    call = {"sub_type": "tool_call", "tool_id": "nested-1", "tool_name": "bash"}
    assert [item for item in output if item["sub_type"] == "tool_call"] == [
        {**call, "input": None, "status": "running"},
        {**call, "input": {"command": "echo ok"}, "status": "running"},
    ]
    deltas = [item["arguments_delta"] for item in output if item["sub_type"] == "tool_call_delta"]
    assert "".join(deltas) == '{"command":"echo ok"}'
    assert awaited == ["ToolCallStartEvent", "ToolCallEndEvent"]
