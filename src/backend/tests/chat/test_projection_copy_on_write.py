"""Folding an event never changes the projection it started from, whatever the event touches."""

import copy

import pytest
from core.chat.projection.reducer import fold_projection, new_projection

_SETUP = [
    {"type": "thinking", "delta": "想"},
    {"type": "tool_call", "tool_id": "a", "tool_name": "x", "tool_args": {"q": 1}},
    {"type": "tool_call", "tool_id": "b", "tool_name": "call_subagent", "tool_args": {}},
    {"type": "subagent_event", "parent_tool_id": "b", "sub_type": "content", "delta": "子"},
    {"type": "subagent_event", "parent_tool_id": "b", "sub_type": "tool_call", "tool_id": "c"},
    {"type": "compaction_progress", "id": "p", "status": "running"},
    {"type": "content", "delta": "正文", "citations": [{"id": 1}]},
]


@pytest.mark.parametrize(
    "event",
    [
        {"type": "content", "delta": "继续"},
        {"type": "thinking", "delta": "又想"},
        {"type": "content_replace", "content": "换"},
        {"type": "tool_call_delta", "tool_id": "a", "arguments_delta": "{"},
        {"type": "tool_result", "tool_id": "a", "result": "r"},
        {"type": "tool_call_start", "tool_id": "new", "tool_name": "y"},
        {"type": "subagent_event", "parent_tool_id": "b", "sub_type": "content", "delta": "续"},
        {
            "type": "subagent_event",
            "parent_tool_id": "b",
            "sub_type": "tool_result",
            "tool_id": "c",
        },
        {"type": "subagent_event", "parent_tool_id": "b", "sub_type": "end", "ok": True},
        {"type": "compaction_progress", "id": "p", "status": "completed"},
        {"type": "steer_applied", "had_assistant_output": True, "message": "改"},
        {"type": "content", "delta": "引", "citations": [{"id": 2}]},
        {"type": "__terminal__"},
    ],
    ids=lambda event: f"{event['type']}-{event.get('sub_type', '')}",
)
def test_the_published_projection_is_left_as_it_was(event):
    base = new_projection("run")
    for offset, step in enumerate(_SETUP, start=1):
        base = fold_projection(base, {**step, "_offset": offset})
    before = copy.deepcopy(base)
    folded = fold_projection(base, {**event, "_offset": 50})
    assert base == before
    assert folded != before
