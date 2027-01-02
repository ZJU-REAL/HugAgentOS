"""Responses 线的历史回传：思考条目原样发回，工具调用与结果按同一个 call_id 配对。

AgentScope 自带的 formatter 回发 reasoning 条目时 ``content`` 恒为空、也不带
``encrypted_content``，而思考回传真正依赖的正是这两样。
"""

from __future__ import annotations

import pytest
from agentscope.message import Msg, TextBlock, ThinkingBlock, ToolCallBlock, ToolResultBlock

from core.models.chat.responses import REASONING_ITEMS_ATTR, WIRE_PROTOCOL, ResponsesReplayFormatter

PROVIDER = "openai_compatible"
MODEL = "test-model"
ITEMS = [
    {
        "type": "reasoning",
        "id": "rs_1",
        "summary": [{"type": "summary_text", "text": "先查天气"}],
        "content": [],
        "encrypted_content": "ENCRYPTED-BLOB",
    },
    # 自建 vLLM 不产出加密串，思考正文在 content 里。
    {
        "type": "reasoning",
        "id": "rs_2",
        "summary": [],
        "content": [{"type": "reasoning_text", "text": "用户要北京天气，应调用工具"}],
    },
]


async def _rows(*messages: Msg) -> list[dict]:
    formatter = ResponsesReplayFormatter(
        replay_provider=PROVIDER, replay_model=MODEL, replay_protocol=WIRE_PROTOCOL
    )
    return await formatter.format(list(messages))


def _turn(items: list[dict] | None, provider: str = PROVIDER) -> Msg:
    thinking = ThinkingBlock(
        thinking="想一下", provider=provider, model=MODEL, protocol=WIRE_PROTOCOL
    )
    if items is not None:
        thinking.reasoning_item_id = items[-1]["id"]
        setattr(thinking, REASONING_ITEMS_ATTR, items)
    call = ToolCallBlock(id="fc_1", name="get_weather", input='{"city": "北京"}')
    return Msg(name="assistant", content=[thinking, call], role="assistant")


@pytest.mark.asyncio
async def test_every_reasoning_item_is_replayed_verbatim_right_before_its_call():
    """一轮里上游给了多条，AgentScope 只留最后一条的 id；不能因此丢掉前面的。"""
    rows = await _rows(_turn(ITEMS))

    assert rows[:2] == ITEMS
    assert rows[2]["type"] == "function_call"


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", [_turn(None), _turn(ITEMS, provider="some-other-vendor")])
async def test_missing_or_foreign_items_are_never_replayed_as_native(turn):
    """上游没多给就不凭空造；换模型后旧思考不能伪装成当前模型的推理。"""
    assert not [r for r in await _rows(turn) if r.get("type") == "reasoning"]


@pytest.mark.asyncio
async def test_calls_pair_with_outputs_and_messages_carry_an_explicit_type():
    call_id = "call_00_JsdbgnSxi85atlacyJeb5187"
    call = ToolCallBlock(id=call_id, name="aggregate", input="{}")
    result = ToolResultBlock(
        id=call_id, name="aggregate", output=[TextBlock(text="ok")], state="success"
    )
    items = await _rows(
        Msg(name="user", role="user", content=[TextBlock(text="继续")]),
        Msg(name="assistant", role="assistant", content=[TextBlock(text="我来查"), call]),
        Msg(name="assistant", role="assistant", content=[result]),
    )

    kinds = ["message", "message", "function_call", "function_call_output"]
    assert [item["type"] for item in items] == kinds
    assert [item["content"][0]["type"] for item in items[:2]] == ["input_text", "output_text"]
    assert [item["call_id"] for item in items[2:]] == [call_id, call_id]
