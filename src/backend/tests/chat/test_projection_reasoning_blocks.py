"""The live run snapshot keeps reasoning, answer text and tools as plain ordered blocks."""

from core.chat.projection.reducer import fold_projection, new_projection


def _fold(*events):
    state = new_projection("r")
    for event in events:
        state = fold_projection(state, event)
    return state


def test_thinking_and_text_fold_into_plain_blocks():
    state = _fold(
        {"type": "thinking", "delta": "先想"},
        {"type": "thinking", "delta": "再想"},
        {"type": "content", "delta": "正文里的 <think> 原样保留"},
        {"type": "tool_call", "tool_id": "t", "tool_name": "search"},
        {"type": "tool_result", "tool_id": "t", "tool_name": "search", "result": "ok"},
        {"type": "plan_update", "steps": []},
        {"type": "content", "delta": "收尾。"},
    )

    assert state["blocks"] == [
        {"kind": "thinking", "content": "先想再想"},
        {"kind": "text", "content": "正文里的 <think> 原样保留"},
        {"kind": "tool", "index": 0},
        {"kind": "text", "content": "收尾。"},
    ]
    assert state["tools"][0]["status"] == "success"
    assert "structured_reasoning" not in state


def test_content_replace_appends_the_reviewed_answer():
    state = _fold(
        {"type": "thinking", "delta": "核对"},
        {"type": "content", "delta": "草稿"},
        {"type": "content_replace", "content": "修订答案。"},
    )

    assert state["blocks"][-1] == {"kind": "answer", "content": "修订答案。"}
    assert "structured_reasoning" not in state
