"""Where compaction may cut a history into the summarized part and the verbatim tail."""

from core.agent.context import compaction as C


def _call(call_id):
    return {"type": "tool_call", "id": call_id, "name": "t", "input": "{}"}


def _result(call_id, output="r"):
    return {"type": "tool_result", "id": call_id, "name": "t", "output": output}


def _turn(question, call_id):
    """One user turn answered through a tool call: user → assistant step → tool row."""
    thinking = {"type": "thinking", "thinking": f"think about {question}"}
    return [
        {"role": "user", "content": question},
        {"role": "assistant", "content": [thinking, _call(call_id)]},
        {"role": "tool", "content": [_result(call_id)]},
    ]


def _split(history, keep):
    """Split so that the rows (or blocks) in ``keep`` just fit into the verbatim tail."""
    tokens = sum(
        C.approx_token_count(C.render_content_for_summary(row["content"])) for row in keep
    )
    return C.split_history_for_compaction(history, keep_recent_tokens=tokens)


def test_split_keeps_the_longest_tail_that_starts_at_a_legal_boundary():
    history = _turn("q1", "c1") + _turn("q2", "c2")
    assert _split(history, history[3:]) == (history[:3], history[3:])
    # The last tool row alone would fit, but a tail may not begin with an orphan result.
    assert _split(history, history[-1:]) == (history, [])


def test_split_cuts_inside_an_accumulated_assistant_row_only_at_step_starts():
    last_step = [{"type": "thinking", "thinking": "B"}, {"type": "text", "text": "final"}]
    blocks = [_call("c1"), _result("c1", "big " * 200), *last_step]
    live = [{"role": "user", "content": "q"}, {"role": "assistant", "content": blocks}]
    older, recent = _split(live, [{"content": last_step}])
    assert recent[0]["content"] == last_step
    assert [row["role"] for row in older] == ["user", "assistant", "tool"]


def test_split_waits_for_pending_tool_calls_before_cutting():
    history = [
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": [_call("c1")]},
        {"role": "assistant", "content": [{"type": "text", "text": "premature"}]},
        {"role": "tool", "content": [_result("c1")]},
    ]
    assert _split(history, history) == ([], history)
    # The cut can only sit where c1 is answered.
    assert C.split_history_for_compaction(history, keep_recent_tokens=3)[1] == []


def test_split_does_not_open_the_tail_with_a_previous_summary():
    summary = {"role": "user", "content": C.format_summary_text("old")}
    question = {"role": "user", "content": "new question"}
    assert _split([summary, question], [summary, question]) == ([summary], [question])
