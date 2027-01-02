"""The loop reviewer's own tool calls must be stored, linked to its review record."""

import asyncio

import pytest
from core.foundation.db.models import SubAgentCallLog, ToolCallLog
from core.foundation.observability import log_writer
from orchestration.loops import reviewer
from sqlalchemy.orm import sessionmaker
from tests.db_support import patch_session_local


class _ReadingReviewer:
    """Stands in for the model: reads one file through the real tool-log writer, then rules."""

    def __init__(self, agent, clients):
        pass

    async def stream(self, messages, context):
        yield "tool_call", {"name": "Read"}
        await log_writer.write_tool_call(
            {"tool_name": "Read", "tool_args": {"path": "index.html"}, "tool_result": "<h1>ok</h1>"}
        )
        yield "text_delta", '{"verdict": "done", "evidence": "index.html: <h1>ok</h1>"}'


@pytest.mark.asyncio
async def test_reviewer_tool_calls_are_stored_under_the_review(db_session, monkeypatch):
    async def create_agent(request):
        return object(), []

    async def close_clients(clients):
        pass

    patch_session_local(
        monkeypatch,
        sessionmaker(bind=db_session.get_bind()),
        "core.foundation.observability.log_records",
    )
    monkeypatch.setattr("core.agent.assembly.create_agent_executor", create_agent)
    monkeypatch.setattr("core.agent.mcp.cleanup.close_clients", close_clients)
    monkeypatch.setattr(
        "core.agent.loop.streaming.streaming_agent.StreamingAgent", _ReadingReviewer
    )
    monkeypatch.setattr(
        "core.workspace.sandbox.sessions.keepalive.start_session_keepalive",
        lambda session_id: asyncio.create_task(asyncio.sleep(60)),
    )

    result = await reviewer.review_requirement(
        objective="goal",
        requirement_desc="build the page",
        acceptance_criteria=[],
        worker_summary="",
        session_id="workspace",
        user_id="unit",
    )
    assert result["verdict"] == "done"

    review = db_session.query(SubAgentCallLog).one()
    call = db_session.query(ToolCallLog).one()
    assert review.subagent_type == "loop_reviewer"
    assert (call.tool_name, call.source, call.subagent_log_id) == ("Read", "subagent", review.id)
