"""A tool that returns a structured error must still leave a row in tool_call_logs."""

import pytest
from core.foundation.db.models import ToolCallLog
from core.foundation.observability import log_records
from sqlalchemy.orm import sessionmaker


@pytest.mark.parametrize(
    "declared, result, expected",
    [
        ("success", {"error": "upstream timed out"}, "failed"),
        ("success", '{"error": "upstream timed out"}', "failed"),
        ("success", [{"type": "text", "text": '{"error": "rate limited"}'}], "failed"),
        ("failed", None, "failed"),
        ("success", {"items": []}, "success"),
    ],
)
def test_tool_call_is_logged_with_the_status_readers_filter_on(
    db_session, monkeypatch, declared, result, expected
):
    monkeypatch.setattr(log_records, "SessionLocal", sessionmaker(bind=db_session.get_bind()))

    log_records.write_tool_call_sync(
        {"id": "call-1", "tool_name": "list_datasets", "status": declared, "tool_result": result}
    )

    assert [row.status for row in db_session.query(ToolCallLog).all()] == [expected]
