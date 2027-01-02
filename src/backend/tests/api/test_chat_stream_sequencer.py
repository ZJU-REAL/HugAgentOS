"""Route-level concurrency proof for chat rerun / edit admission."""

from __future__ import annotations

import asyncio

import api.routes.v1.chats.reruns as chat_reruns
import api.transports.run_sse as run_sse
import core.chat.admission.invocation as chat_invocation
import core.chat.admission.request_context as chat_request_context
import core.chat.operations.schemas as chat_models
import core.chat.admission.session_context as chat_session_context
import core.chat.worker.launch as admission
import core.foundation.db.engine as db_engine
import core.foundation.infra.responses as responses
import pytest
from core.chat.admission.sequencer import ChatSequencer
from core.chat.service import ChatService
from core.foundation.db.models import ChatMessage
from fastapi import HTTPException
from tests.api.conftest import (
    patch_common_chat_route as _patch_common_chat_route,
    route_database as _route_database,
    route_user as _user,
)


def _setup_rerun(monkeypatch, tmp_path, db_name: str, seed_messages: list[tuple]):
    engine, Session = _route_database(tmp_path, db_name)
    with Session() as db:
        service = ChatService(db)
        for item in seed_messages:
            role, content = item[0], item[1]
            extra = item[2] if len(item) > 2 else None
            kwargs = {"extra_data": extra} if extra is not None else {}
            service.add_message(chat_id="chat-1", role=role, content=content, **kwargs)
    _patch_common_chat_route(monkeypatch)
    monkeypatch.setattr(db_engine, "SessionLocal", Session)
    return engine, Session


@pytest.mark.parametrize(
    ("db_name", "seed_messages", "invoke"),
    [
        pytest.param(
            "regenerate.db",
            [("user", "question"), ("assistant", "answer")],
            lambda: chat_reruns.regenerate_message(
                "chat-1", chat_models.RegenerateRequest(message_index=1), user=_user()
            ),
            id="regenerate_busy",
        ),
        pytest.param(
            "edit.db",
            [
                ("user", "keep"),
                ("assistant", "kept reply"),
                ("user", "old wording"),
                ("assistant", "old reply"),
            ],
            lambda: chat_reruns.edit_and_resend(
                "chat-1",
                chat_models.EditAndResendRequest(message_index=2, new_content="new wording"),
                user=_user(),
            ),
            id="edit_busy",
        ),
    ],
)
def test_busy_rerun_does_not_delete_existing_history(monkeypatch, tmp_path, db_name, seed_messages, invoke):
    engine, Session = _setup_rerun(monkeypatch, tmp_path, db_name, seed_messages)
    with Session() as db:
        winner = ChatSequencer(db).accept_main_run(
            chat_id="chat-1",
            user_id="user-1",
            user_content="already running",
            request_payload={"kind": "stream"},
        )

    with pytest.raises(HTTPException) as raised:
        asyncio.run(invoke())

    assert raised.value.status_code == 409
    assert raised.value.detail["active_run"]["run_id"] == winner.run.run_id
    with Session() as db:
        assert [row.content for row in db.query(ChatMessage).order_by(ChatMessage.chat_seq)] == [
            *[content for _, content in seed_messages],
            "already running",
            "",
        ]
    engine.dispose()


def test_edit_replays_original_turn_invocation(monkeypatch, tmp_path):
    saved_extra = {
        "attachments": [{"name": "a.png", "mime_type": "image/png", "file_id": "file-1"}],
        "skill_id": "skill-1",
        "skill_name": "PPT 设计",
        "connector_id": "mcp-1",
        "connector_name": "内网检索",
        "plugin_id": "office@user-1",
        "plugin_name": "办公套件",
        "mention_agent_id": "agent-1",
        "mention_name": "研究员",
        "quoted_follow_up": {"text": "原文引用"},
    }
    engine, Session = _setup_rerun(
        monkeypatch,
        tmp_path,
        "edit-invocation.db",
        [("user", "old wording", saved_extra), ("assistant", "old reply")],
    )
    captured: dict = {}

    def capture_ctx(request, *_args, **_kwargs):
        captured["request"] = request
        return {}

    async def fake_start_run(run, turn_input):
        captured.update(vars(turn_input))
        return run

    monkeypatch.setattr(
        chat_invocation, "resolve_explicit_capability_invocation", lambda _db, request, _uid: request
    )
    monkeypatch.setattr(chat_request_context, "build_ctx", capture_ctx)
    monkeypatch.setattr(chat_session_context, "load_session_messages", lambda *_args: [])
    monkeypatch.setattr(responses, "sse_response", lambda stream: stream)
    monkeypatch.setattr(run_sse, "follow_run_as_sse", lambda *_a, **_k: None)
    monkeypatch.setattr(admission, "start_run", fake_start_run)
    body = chat_models.EditAndResendRequest(message_index=0, new_content="new wording")
    asyncio.run(chat_reruns.edit_and_resend("chat-1", body, user=_user()))

    names = [key for key in saved_extra if key not in ("attachments", "quoted_follow_up")]
    request = captured["request"]
    assert [item.file_id for item in request.attachments] == ["file-1"]
    assert {key: getattr(request, key) for key in names} == {key: saved_extra[key] for key in names}
    assert "原文引用" in captured["effective_user_message"]
    with Session() as db:
        # The edited turn replaces the old wording and its reply.
        edited, reply = db.query(ChatMessage).order_by(ChatMessage.chat_seq).all()
    assert (edited.content, reply.content) == ("new wording", "")
    assert edited.extra_data["attachments"] == saved_extra["attachments"]
    for key in ("skill_name", "connector_name", "plugin_name", "mention_name"):
        assert edited.extra_data[key] == saved_extra[key]
    engine.dispose()
