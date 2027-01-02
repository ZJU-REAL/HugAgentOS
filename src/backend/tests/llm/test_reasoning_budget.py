"""Reasoning is budgeted and reported as its own category, not folded into messages."""

from core.agent.context.budget.usage import BREAKDOWN_KEYS, _manifest_breakdown
from core.agent.context.messages.adapter import AgentScopeContextAdapter
from core.foundation.harness.constants import KIND_ASSISTANT, KIND_THINKING, KIND_TOOL_CALL

_THINKING = {"type": "thinking", "thinking": "先查论文再对比专利，" * 20}
_TEXT = {"type": "text", "text": "最终答案"}
_CALL = {"type": "tool_call", "id": "c1", "name": "paper_search", "input": "{}"}


def _items(*content):
    row = {"role": "assistant", "content": list(content)}
    return AgentScopeContextAdapter().items_from_session_dict(row, created_seq=0)


def _breakdown(items):
    return _manifest_breakdown({"included": [item.to_manifest() for item in items]})


def test_reasoning_lands_in_the_thinking_bucket():
    items = _items(_THINKING, _TEXT, _CALL)
    assert [item.kind for item in items] == [KIND_THINKING, KIND_ASSISTANT, KIND_TOOL_CALL]
    breakdown = _breakdown(items)
    assert set(breakdown) == set(BREAKDOWN_KEYS)
    # The reasoning dwarfs the answer; filed as a message the two would be indistinguishable.
    assert breakdown["thinking"] > breakdown["messages"] > 0
    assert breakdown["tools"] > 0
    assert _breakdown(_items(_TEXT))["thinking"] == 0


def test_reasoning_round_trips_as_a_thinking_block_not_as_body_text():
    # Flattened to a bare string, the monologue would come back as the assistant's answer.
    msg = AgentScopeContextAdapter().messages_from_items(_items(_THINKING, _TEXT))[0]
    assert [block.type for block in msg.get_content_blocks()] == ["thinking", "text"]
    assert msg.get_text_content() == "最终答案"
