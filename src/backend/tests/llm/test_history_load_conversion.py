"""A persisted history row becomes its AgentScope message in one conversion."""

import pytest
from core.agent.constants import SESSION_CONTEXT_META_KEY
from core.agent.context import items as items_module
from core.agent.context.messages.adapter import AgentScopeContextAdapter
from core.agent.context.messages.history import session_to_msgs

_REMINDER = {
    "kind": "reminder",
    "origin": "harness:job_wakeup:job_finish",
    "trust": "system",
    "visibility": "model",
    "priority": 950,
    "token_budget": 4_000,
    "truncation_policy": "never",
    "cache_class": "dynamic",
    "render_role": "user",
}
_CALL = {"type": "tool_call", "id": "c1", "name": "search", "input": "{}"}
_RESULT = {"type": "tool_result", "id": "c1", "name": "search", "output": "r", "state": "success"}
_IMAGE = {"type": "url", "url": "https://example.invalid/a.png", "media_type": "image/png"}
_THINKING = {"type": "thinking", "thinking": "想", "provider": "deepseek", "signature": "s"}


def _text(text):
    return {"type": "text", "text": text}


@pytest.mark.parametrize(
    "row,role,name,blocks,kinds",
    [
        ({"role": "system", "content": "rules"}, "system", "system", ["text"], ["system_rule"]),
        ({"role": "human", "content": "别名"}, "user", "human", ["text"], ["user_input"]),
        ({"role": "ai", "content": "别名"}, "assistant", "ai", ["text"], ["assistant_history"]),
        ({"role": "weird", "content": "未知"}, "user", "weird", ["text"], ["user_input"]),
        (
            {"role": "assistant", "name": "planner", "content": [_THINKING, _text("先查"), _CALL]},
            "assistant",
            "planner",
            ["thinking", "text", "tool_call"],
            ["thinking", "assistant_history", "tool_call"],
        ),
        ({"role": "tool", "content": [_RESULT]}, "assistant", "tool", ["tool_result"], ["tool_result"]),
        (
            {"role": "user", "content": [_text("看图"), {"type": "data", "source": _IMAGE}]},
            "user",
            "user",
            ["text", "data"],
            ["user_input", "attachment"],
        ),
    ],
)
def test_each_row_kind_becomes_one_message(row, role, name, blocks, kinds):
    [message] = session_to_msgs([row])
    assert (message.role, message.name) == (role, name)
    assert [block.type for block in message.content] == blocks
    items = AgentScopeContextAdapter().items_from_messages([message])
    assert [item.kind for item in items] == kinds


def test_explicit_provenance_and_visibility_survive_loading():
    hidden = {**_REMINDER, "visibility": "trace"}
    rows = [
        {"role": "user", "content": ""},  # skipped, but it keeps its index
        {"role": "user", "content": "wake", SESSION_CONTEXT_META_KEY: _REMINDER},
        {"role": "user", "content": "hidden", SESSION_CONTEXT_META_KEY: hidden},
    ]
    messages = session_to_msgs(rows)
    assert "hidden" not in str([message.content for message in messages])
    item = AgentScopeContextAdapter().items_from_messages(messages)[0]
    assert item.item_id == "session:1:block:0"
    assert _REMINDER.items() <= {key: getattr(item, key) for key in _REMINDER}.items()


def test_loading_history_builds_no_context_items(monkeypatch):
    """Cost property: no item construction, hashing or token counting while loading."""
    monkeypatch.setattr(
        items_module.ContextItem, "create", lambda *a, **k: pytest.fail("built a context item")
    )
    rows = [{"role": "user", "content": "q"}, {"role": "assistant", "content": [_CALL]}] * 50
    assert len(session_to_msgs(rows)) == 100
