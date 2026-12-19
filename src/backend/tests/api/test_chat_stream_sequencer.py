"""Route-level concurrency proof for chat rerun / edit admission."""

from __future__ import annotations

import asyncio

import api.routes.v1.chats.reruns as chat_reruns
import api.transports.run_sse as run_sse
import core.chat.operations.invocation as chat_invocation
import core.chat.operations.request_context as chat_request_context
import core.chat.operations.schemas as chat_models
import core.chat.operations.session_context as chat_session_context
import core.chat.runtime.admission as admission
import core.db.engine as db_engine
import core.infra.responses as responses
import pytest
from core.chat.sequencer import ChatSequencer
from core.chat.service import ChatService
from core.db.models import ChatMessage, ChatRun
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


def test_regenerate_admits_then_deletes_tail_and_launches_reserved_run(monkeypatch, tmp_path):
    engine, Session = _setup_rerun(
        monkeypatch,
        tmp_path,
        "regenerate-success.db",
        [("user", "question"), ("assistant", "old answer"), ("user", "later")],
    )
    launched: dict = {}

    def load_after_admission(service, _chat_id, _user_id):
        assert [row.content for row in service.db.query(ChatMessage).order_by(ChatMessage.chat_seq)] == [
            "question",
            "",
        ]
        return [{"role": "user", "content": "question"}]

    async def fake_start_run(**kwargs):
        launched.update(kwargs)
        launched["accepted_assistant_chat_seq"] = kwargs["accepted_run"].assistant_chat_seq
        return kwargs["accepted_run"]

    async def empty_follow(_run_id, *, chat_id):
        if False:  # pragma: no cover
            yield chat_id

    monkeypatch.setattr(chat_session_context, "load_session_messages", load_after_admission)
    monkeypatch.setattr(admission, "start_run", fake_start_run)
    monkeypatch.setattr(run_sse, "follow_run_as_sse", empty_follow)

    asyncio.run(
        chat_reruns.regenerate_message("chat-1", chat_models.RegenerateRequest(message_index=1), user=_user())
    )

    assert (launched["raw_user_message"], launched["accepted_assistant_chat_seq"]) == ("question", 4)
    with Session() as db:
        run = db.query(ChatRun).one()
        assert (run.status, run.writer_slot, run.user_chat_seq, run.assistant_chat_seq) == (
            "pending",
            "main",
            1,
            4,
        )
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

    def resolve_invocation(_db, request, _user_id):
        request._resolved_mcp_ids = [request.connector_id] if request.connector_id else []
        return request

    def capture_ctx(request, *_args, **_kwargs):
        captured["request"] = request
        return {}

    async def fake_start_run(**kwargs):
        captured["start_run"] = kwargs
        return kwargs["accepted_run"]

    monkeypatch.setattr(chat_invocation, "resolve_explicit_capability_invocation", resolve_invocation)
    monkeypatch.setattr(chat_request_context, "build_ctx", capture_ctx)
    monkeypatch.setattr(chat_session_context, "load_session_messages", lambda *_args: [])
    monkeypatch.setattr(responses, "sse_response", lambda stream: stream)
    monkeypatch.setattr(run_sse, "follow_run_as_sse", lambda *_a, **_k: None)
    monkeypatch.setattr(admission, "start_run", fake_start_run)

    asyncio.run(
        chat_reruns.edit_and_resend(
            "chat-1",
            chat_models.EditAndResendRequest(message_index=0, new_content="new wording"),
            user=_user(),
        )
    )

    request = captured["request"]
    assert [item.file_id for item in request.attachments] == ["file-1"]
    assert (request.skill_id, request.skill_name) == ("skill-1", "PPT 设计")
    assert (request.connector_id, request.connector_name) == ("mcp-1", "内网检索")
    assert request._resolved_mcp_ids == ["mcp-1"]
    assert (request.plugin_id, request.plugin_name) == ("office@user-1", "办公套件")
    assert (request.mention_agent_id, request.mention_name) == ("agent-1", "研究员")
    assert "原文引用" in captured["start_run"]["effective_user_message"]

    with Session() as db:
        edited = db.query(ChatMessage).filter(ChatMessage.role == "user").order_by(ChatMessage.chat_seq).all()[-1]
    assert edited.content == "new wording"
    assert edited.extra_data["attachments"] == saved_extra["attachments"]
    for key in ("skill_name", "connector_name", "plugin_name", "mention_name"):
        assert edited.extra_data[key] == saved_extra[key]
    engine.dispose()
