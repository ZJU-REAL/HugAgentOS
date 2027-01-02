"""A tool card's clock comes from the stored log, so a reload does not restart it."""

from core.chat.messages.tool_log import (
    attach_tool_result,
    build_tool_call_event,
    upsert_tool_call,
)


def test_opening_a_call_records_when_it_started():
    log: list = []
    evt = build_tool_call_event(
        {"tool_name": "read_file", "tool_id": "call_1", "tool_args": {"path": "a.txt"}},
        "chat_1",
        log,
    )
    assert isinstance(log[0]["started_at"], int)
    # The same stamp goes out on the wire, so a live card and a replayed one
    # count from the same instant.
    assert evt["started_at"] == log[0]["started_at"]


def test_a_repeat_event_keeps_the_original_start():
    """Streamed arguments arrive after the card opens; that backfill must not
    reset the clock to the later moment."""
    log: list = []
    upsert_tool_call(log, {"tool_name": "read_file", "tool_id": "call_1", "tool_args": {}})
    opened_at = log[0]["started_at"]
    upsert_tool_call(
        log, {"tool_name": "read_file", "tool_id": "call_1", "tool_args": {"path": "a.txt"}}
    )
    assert len(log) == 1
    assert log[0]["tool_args"] == {"path": "a.txt"}
    assert log[0]["started_at"] == opened_at


def test_closing_a_call_freezes_how_long_it_took():
    log: list = []
    upsert_tool_call(log, {"tool_name": "read_file", "tool_id": "call_1"})
    log[0]["started_at"] -= 4_000  # pretend the call ran for four seconds

    duration = attach_tool_result(log, "call_1", "read_file", {"ok": True})

    assert duration is not None and 4_000 <= duration < 5_000
    assert log[0]["duration_ms"] == duration
    assert log[0]["status"] == "success"
