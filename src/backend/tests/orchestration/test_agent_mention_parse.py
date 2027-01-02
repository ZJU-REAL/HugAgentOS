"""``@agent`` mention parsing: longest name wins, message order is preserved.

Agent names that share a prefix (``搜索`` / ``搜索助手``, ``bot`` / ``botanist``)
must not produce a false mention of the shorter name, otherwise the prompt hint
built from the result tells the main model to call an agent nobody mentioned.
"""

from __future__ import annotations

import pytest
from core.agent.turn.preparation.subagents import parse_agent_mentions as parse

_AGENTS_CN = [
    {"name": "搜索", "agent_id": "A"},
    {"name": "搜索助手", "agent_id": "B"},
]
_AGENTS_EN = [
    {"name": "bot", "agent_id": "X"},
    {"name": "botanist", "agent_id": "Y"},
]


@pytest.mark.parametrize(
    ("text", "agents", "expected"),
    [
        ("@搜索助手 帮我查一下", _AGENTS_CN, ["B"]),
        ("@搜索 今天天气", _AGENTS_CN, ["A"]),
        ("@搜索助手 然后 @搜索", _AGENTS_CN, ["B", "A"]),
        ("@搜索 @搜索 hi", _AGENTS_CN, ["A"]),
        ("帮我搜索一下天气", _AGENTS_CN, []),
        ("Hi @bot please", _AGENTS_EN, ["X"]),
        ("Hi @botanist please", _AGENTS_EN, ["Y"]),
        ("@搜索", [{"name": "", "agent_id": "Z"}, {"agent_id": "Z"}], []),
    ],
)
def test_longest_name_wins_and_message_order_is_kept(text, agents, expected):
    assert parse(text, agents) == expected
