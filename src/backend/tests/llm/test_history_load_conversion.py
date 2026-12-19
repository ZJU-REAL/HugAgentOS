"""A persisted history row becomes its AgentScope message in one conversion.

The row used to go dict → Msg → context items (normalized, hashed, token-counted)
→ Msg; the hash and estimate were then recomputed by the request assembly anyway.
These tests pin that the single conversion yields what the request assembly read
from the old one, and that loading no longer builds context items at all.
"""

from __future__ import annotations

import pytest
from agentscope.message import Msg

from core.llm.constants import CONTEXT_META_KEY, SESSION_CONTEXT_META_KEY
from core.infra.immutable import thaw_json
from core.llm.context import items as items_module
from core.llm.context.adapter import AgentScopeContextAdapter
from core.llm.context.rendering import next_context_sequence
from core.llm.runtime import message_compat
from core.llm.runtime.message_compat import session_to_msgs

_VOLATILE = {"id", "created_at", "finished_at"}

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

ROWS = [
    {"role": "system", "content": "rules"},
    {"role": "user", "content": "问题一"},
    {
        "role": "assistant",
        "content": [
            {"type": "thinking", "thinking": "想", "provider": "deepseek", "model": "v4", "signature": "s"},
            {"type": "text", "text": "先查", "extra": 1},
            {"type": "tool_call", "id": "c1", "name": "search", "input": "{}"},
            {"type": "tool_call", "id": "c2", "name": "read", "input": "{}"},
        ],
    },
    {
        "role": "tool",
        "content": [
            {"type": "tool_result", "id": "c1", "name": "search", "output": [{"type": "text", "text": "r1"}],
             "state": "success"},
            {"type": "tool_result", "id": "c2", "name": "read", "output": "r2", "state": "interrupted"},
        ],
    },
    {"role": "user", "content": "", "note": "empty rows are skipped but keep their index"},
    {"role": "assistant", "content": [{"type": "text", "text": "答"}], "name": "planner"},
    {"role": "user", "content": "wake", SESSION_CONTEXT_META_KEY: dict(_REMINDER)},
    {"role": "user", "content": "hidden", SESSION_CONTEXT_META_KEY: {**_REMINDER, "visibility": "trace"}},
    {
        "role": "user",
        "content": [
            {"type": "text", "text": "看图"},
            {"type": "data", "source": {"type": "url", "url": "https://example.invalid/a.png",
                                        "media_type": "image/png"}, "name": "a.png"},
        ],
    },
    {"role": "human", "content": "别名角色"},
    {"role": "ai", "content": "别名回答"},
    {"role": "weird", "content": "未知角色按用户"},
]


def _old_dict_to_msg(d, *, created_seq):
    """The previous conversion, kept here as the reference it must match."""
    role = d.get("role", "user")
    name = d.get("name", role)
    role = {"human": "user", "ai": "assistant", "tool": "assistant"}.get(role, role)
    if role not in ("user", "assistant", "system"):
        role = "user"
    prepared = dict(d)
    prepared.update(role=role, name=name, content=d.get("content", ""))
    # The old adapter method ``message_from_session_dict``, inlined: the row's
    # context items rendered back to one message, or an empty message.
    adapter = AgentScopeContextAdapter()
    rendered = adapter.messages_from_items(
        adapter.items_from_session_dict(prepared, created_seq=created_seq)
    )
    if rendered:
        return rendered[0]
    return Msg(name=str(name or role), role=role, content=[], metadata={CONTEXT_META_KEY: []})


def _old_session_to_msgs(rows):
    return [_old_dict_to_msg(row, created_seq=i) for i, row in enumerate(rows) if row.get("content")]


def _stable(value):
    if isinstance(value, dict):
        return {k: _stable(v) for k, v in value.items() if k not in _VOLATILE}
    if isinstance(value, (list, tuple)):
        return [_stable(v) for v in value]
    return value


def _blocks(msg: Msg):
    return [_stable(b.model_dump(mode="json") if hasattr(b, "model_dump") else b) for b in msg.content]


def _item_view(item):
    return {
        "item_id": item.item_id,
        "kind": item.kind,
        "origin": item.origin,
        "trust": item.trust,
        "visibility": item.visibility,
        "priority": item.priority,
        "token_budget": item.token_budget,
        "truncation_policy": item.truncation_policy,
        "cache_class": item.cache_class,
        "created_seq": item.created_seq,
        "render_role": item.render_role,
        "render_name": item.render_name,
        "pair_id": item.pair_id,
        "message_group": item.message_group,
        "unit_id": item.unit_id,
        "content": _stable(thaw_json(item.content)),
    }


def test_single_conversion_matches_what_the_assembly_read_from_the_old_one():
    new = session_to_msgs(ROWS)
    old = _old_session_to_msgs(ROWS)

    assert [(m.role, m.name) for m in new] == [(m.role, m.name) for m in old]
    assert [_blocks(m) for m in new] == [_blocks(m) for m in old]
    adapter = AgentScopeContextAdapter()
    assert [_item_view(i) for i in adapter.items_from_messages(new)] == [
        _item_view(i) for i in adapter.items_from_messages(old)
    ]
    assert next_context_sequence(new) == next_context_sequence(old)


@pytest.mark.parametrize("row", ROWS[:4] + ROWS[6:])
def test_each_row_kind_converts_like_before(row):
    new = message_compat.dict_to_msg(row, created_seq=7)
    old = _old_dict_to_msg(row, created_seq=7)
    assert (new.role, new.name, _blocks(new)) == (old.role, old.name, _blocks(old))


def test_loading_history_builds_no_context_items(monkeypatch):
    """Cost property: no item construction, hashing or token counting while loading."""
    created = []
    original = items_module.ContextItem.create.__func__

    def counting(cls, **kwargs):
        created.append(kwargs.get("item_id"))
        return original(cls, **kwargs)

    monkeypatch.setattr(items_module.ContextItem, "create", classmethod(counting))
    rows = ROWS * 50
    msgs = session_to_msgs(rows)
    assert created == []
    assert len(msgs) == len([r for r in rows if r.get("content")])
