"""Reasoning travels only on the thinking channel; answer text is never filtered.

enable_thinking=False 时模型可能照常思考（例如定时任务把 enable_thinking 置 False，
但没有把 chat_mode 降到 fast）。思考只经 ThinkingBlock 到达，关闭时整段丢弃；
正文增量无论开关如何都原样转发，不再按 ``<think>`` 标签解析。
"""

from types import SimpleNamespace

import pytest

from core.chat.tool_log import build_thinking_event
from core.llm.runtime.streaming import StreamingAgent


class TextBlockDeltaEvent:
    def __init__(self, delta):
        self.delta = delta


class ThinkingBlockDeltaEvent:
    def __init__(self, delta):
        self.delta = delta


class ModelCallEndEvent:
    input_tokens = 0
    output_tokens = 0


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


@pytest.mark.asyncio
async def test_model_call_end_reports_usage_without_a_reasoning_marker(monkeypatch):
    from core.llm.context import usage

    monkeypatch.setattr(usage, "build_context_usage_snapshot", lambda *a, **k: {"used": 1})
    s = _streaming(enable_thinking=True)
    events = await _events(s, TextBlockDeltaEvent("无思考的首轮"), ModelCallEndEvent())
    assert events == [("text_delta", "无思考的首轮"), ("context_usage", {"used": 1})]


def test_thinking_event_carries_only_the_delta():
    event = build_thinking_event({"type": "thinking", "delta": "想一想"}, "chat_test")
    assert event == {"type": "thinking", "chat_id": "chat_test", "delta": "想一想"}
