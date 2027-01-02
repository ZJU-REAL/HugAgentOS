"""Past reasoning survives replay from the canonical step record into the model context.

Whether an endpoint accepts it back is the formatter's decision, so the ThinkingBlock
has to reach the formatter at all.
"""

from core.agent.context.messages.history import dict_to_msg
from core.agent.context.model_steps import (
    assistant_row_replay,
    record_assistant_step,
    record_tool_result_step,
)


def _step(thinking, block):
    content = [{"type": "thinking", "thinking": thinking}, block]
    return record_assistant_step(content, provider="deepseek", model="v4", protocol="openai_chat")


def test_replay_keeps_each_step_reasoning_into_the_model_context():
    call = {"type": "tool_call", "id": "c1", "name": "paper_search", "input": '{"q": "agent"}'}
    result = {
        "type": "tool_result",
        "id": "c1",
        "name": "paper_search",
        "output": "4 篇",
        "state": "success",
    }
    answer = {"type": "text", "text": "结论是A"}
    steps = [_step("先查论文", call), record_tool_result_step(result), _step("再对比", answer)]

    rows = assistant_row_replay(content="结论是A", model_steps=steps)

    assert rows[0]["content"][1]["type"] == "tool_call"
    assert answer in rows[2]["content"]
    for index, thinking in ((0, "先查论文"), (2, "再对比")):
        blocks = dict_to_msg(rows[index], created_seq=index).get_content_blocks()
        assert [b.thinking for b in blocks if getattr(b, "thinking", None)] == [thinking]
