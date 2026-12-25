"""ask_user_question 的提问必须穿过工作流层到达 SSE。"""

from __future__ import annotations

import core.agent_runtime.runner as runner
import pytest
from tests.orchestration.conftest import patch_streaming_workflow


@pytest.mark.asyncio
async def test_user_question_events_reach_the_stream(monkeypatch):
    async def _stream(_self, _messages, _context):
        yield "user_question", {
            "request_id": "req-1",
            "questions": [{"id": "q1", "question": "A 还是 B？"}],
        }
        yield "user_question_resolved", {"request_id": "req-1", "outcome": "answered"}

    patch_streaming_workflow(monkeypatch, stream_fn=_stream)

    chunks = [
        chunk
        async for chunk in runner.astream_chat_workflow(
            session_messages=[{"role": "user", "content": "问我一个问题"}],
            user_message="问我一个问题",
            context={
                "run_id": "run-user-question",
                "journal_owner": "worker-user-question",
                "chat_id": "chat-user-question",
                "user_id": "user-user-question",
                "memory_enabled": False,
                "ontology_runtime": {},
            },
        )
    ]

    asked = [chunk for chunk in chunks if chunk.get("type") == "user_question"]
    resolved = [chunk for chunk in chunks if chunk.get("type") == "user_question_resolved"]
    assert [chunk["request_id"] for chunk in asked] == ["req-1"]
    assert asked[0]["questions"][0]["question"] == "A 还是 B？"
    assert [chunk["outcome"] for chunk in resolved] == ["answered"]
