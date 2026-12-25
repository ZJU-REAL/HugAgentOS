"""Reasoning travels only on the thinking channel; answer text is never filtered."""

from types import SimpleNamespace

import pytest

from core.llm.runtime.streaming import StreamingAgent


class TextBlockDeltaEvent:
    def __init__(self, delta):
        self.delta = delta


class ThinkingBlockDeltaEvent:
    def __init__(self, delta):
        self.delta = delta


def _streaming(*, enable_thinking: bool) -> StreamingAgent:
    agent = SimpleNamespace(
        model=SimpleNamespace(context_size=1_000, model="m"),
        state=SimpleNamespace(model_name="m", model_provider_id="p"),
    )
    s = StreamingAgent(agent, mcp_clients=[])
    s._enable_thinking = enable_thinking
    return s


async def _events(s: StreamingAgent, *events) -> list:
    from core.llm.runtime import stream_events

    out = []
    for ev in events:
        if stream_events.is_delta_event(ev):
            mapped = stream_events.map_delta(s, ev)
            out.extend([mapped] if mapped is not None else [])
            continue
        async for item in stream_events.map_event(s, ev):
            out.append(item)
    return out


@pytest.mark.asyncio
@pytest.mark.parametrize("enable_thinking", [False, True])
async def test_answer_text_is_forwarded_verbatim(enable_thinking):
    s = _streaming(enable_thinking=enable_thinking)
    deltas = ["正文里提到 <think> 标签", "</think> 也照样保留", "<"]
    events = await _events(s, *(TextBlockDeltaEvent(d) for d in deltas))
    assert events == [("text_delta", d) for d in deltas]


@pytest.mark.asyncio
async def test_thinking_channel_is_dropped_when_thinking_is_off():
    s = _streaming(enable_thinking=False)
    events = await _events(
        s,
        ThinkingBlockDeltaEvent("推理过程"),
        TextBlockDeltaEvent("答案"),
    )
    assert events == [("text_delta", "答案")]


@pytest.mark.asyncio
async def test_thinking_channel_is_emitted_when_thinking_is_on():
    s = _streaming(enable_thinking=True)
    events = await _events(
        s,
        ThinkingBlockDeltaEvent("推理过程"),
        TextBlockDeltaEvent("答案"),
    )
    assert events == [("thinking_delta", "推理过程"), ("text_delta", "答案")]
