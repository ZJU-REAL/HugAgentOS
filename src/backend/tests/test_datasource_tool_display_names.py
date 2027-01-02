"""Data-source tools (``<prefix>__<suffix>``) get display names from their suffix."""

from core.agent.turn.streaming.events import synthesize_missing_tool_call
from core.foundation.config.display_names import tool_display_name


def test_exact_names_win_and_unknown_names_pass_through():
    assert tool_display_name("web_fetch") == "网页抓取"
    assert tool_display_name("sales_db__unknown_suffix") == "sales_db__unknown_suffix"
    # Not the data-source shape (upper-case / over-long prefix): left untouched.
    assert tool_display_name("Mcp__search") == "Mcp__search"
    assert tool_display_name("x" * 41 + "__search") == "x" * 41 + "__search"


def test_suffix_name_reaches_streamed_tool_call_events():
    evt = synthesize_missing_tool_call("call_1", "sales_db__execute_sql", set())
    assert evt["tool_display_name"] == "执行 SQL 查询"
