"""Responses 思考事件原样交给实际解析器，保留条目身份、分段和增量。"""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agentscope.message import TextBlock, ThinkingBlock
from agentscope.model import OpenAIResponseModel

from core.models.chat.responses import REASONING_ITEMS_ATTR, _attach_reasoning_items, _ReasoningItemCapture


def _event(kind: str, **fields):
    return SimpleNamespace(type=kind, **fields)


class EventStream:
    """An SDK stream: an async context manager that yields the given events."""

    def __init__(self, events):
        self._events = events

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def __aiter__(self):
        for event in self._events:
            yield event


@pytest.mark.asyncio
async def test_reasoning_events_keep_identity_and_parts_in_real_parser():
    def text(item, part, delta):
        kind = "response.reasoning_text.delta"
        return _event(kind, item_id=item, content_index=part, delta=delta)

    events = [
        text("rs_1", 0, "先"),
        text("rs_1", 0, "想想"),
        text("rs_1", 1, "另一段"),
        text("rs_2", 0, "另一条"),
        _event("response.reasoning_summary_text.delta", item_id="rs_1", summary_index=0, delta="摘要"),
        _event("response.output_text.delta", item_id="msg_1", content_index=0, delta="答案"),
    ]
    model = object.__new__(OpenAIResponseModel)
    capture = _ReasoningItemCapture(EventStream(events))
    chunks = [chunk async for chunk in model._parse_stream_response(datetime.now(), capture)]

    blocks = [block for chunk in chunks for block in chunk.content]
    thinking = [block for block in blocks if isinstance(block, ThinkingBlock)]
    assert [block.thinking for block in thinking] == ["先", "想想", "另一段", "另一条", "摘要"]
    assert thinking[0].id == thinking[1].id
    assert len({block.id for block in thinking}) == 4
    assert [block.text for block in blocks if isinstance(block, TextBlock)] == ["答案"]


@pytest.mark.asyncio
async def test_the_completed_item_is_captured_and_events_pass_through_untouched():
    item = {"type": "reasoning", "id": "rs_1", "content": []}
    events = [
        _event("response.reasoning_text.delta", delta=""),
        _event("response.completed", response=SimpleNamespace(output=[item])),
    ]
    capture = _ReasoningItemCapture(EventStream(events))

    assert [event async for event in capture] == events
    assert capture.items == [item]


@pytest.mark.parametrize(
    "streamed,extra,shown",
    [
        # 只在终态条目里给思考的上游，也不能让界面上空着。
        ("", {"content": [{"type": "reasoning_text", "text": "终态思考"}]}, "终态思考"),
        # 逐字流出来的才是用户看到的那份，回填不能把它顶掉。
        ("流出来的", {"content": [{"type": "reasoning_text", "text": "终态思考"}]}, "流出来的"),
        # 加密串是给上游回读的，不是给人看的。
        ("", {"content": [], "encrypted_content": "BLOB"}, ""),
    ],
)
def test_captured_items_only_fill_an_empty_thinking_block(streamed, extra, shown):
    blocks = [ThinkingBlock(thinking=streamed), TextBlock(text="答案")]
    items = [{"type": "reasoning", "id": "rs_1", **extra}]

    _attach_reasoning_items(blocks, items)

    assert blocks[0].thinking == shown
    assert getattr(blocks[0], REASONING_ITEMS_ATTR) == items


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupt", [False, True])
async def test_capture_closes_upstream_on_completion_and_cancellation(interrupt):
    stream = SimpleNamespace(__aenter__=AsyncMock(), __aexit__=AsyncMock(return_value=False))
    error = asyncio.CancelledError if interrupt else None
    with pytest.raises(error) if error else nullcontext():
        async with _ReasoningItemCapture(stream):
            if error:
                raise error()
    stream.__aenter__.assert_awaited_once()
    stream.__aexit__.assert_awaited_once()
    assert stream.__aexit__.call_args.args[0] is error
