"""Reruns preserve current model and prompt surface at real admission boundaries."""

import asyncio

import api.transports.run_sse as run_sse
import core.chat.worker.launch as admission
import pytest
from core.foundation.db.engine import Base
from core.foundation.db.models import ChatRun
from core.chat.service import ChatService
from tests.api.test_chat_stream_sequencer import _patch_common_chat_route, _route_database, _user


def _prepared_route(monkeypatch, Session):
    from core.foundation.db import engine as db_engine

    _patch_common_chat_route(monkeypatch)
    monkeypatch.setattr(db_engine, "SessionLocal", Session)

    async def start(run, turn_input):
        return run

    async def follow(*args, **kwargs):
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(admission, "start_run", start)
    monkeypatch.setattr(run_sse, "follow_run_as_sse", follow)


@pytest.mark.parametrize("operation", ["edit", "regenerate"])
@pytest.mark.parametrize("by_id", [True, False])
def test_a_rerun_deletes_only_from_the_chosen_message(monkeypatch, tmp_path, operation, by_id):
    """A client that loaded only the last page has indexes that mean older messages here, and the
    hidden compaction checkpoint is no message of any client."""
    from api.routes.v1.chats import reruns
    from core.chat.operations import schemas as models
    from core.foundation.db.models import ChatMessage

    engine, Session = _route_database(tmp_path)
    Base.metadata.create_all(engine)
    with Session() as db:
        svc = ChatService(db)
        for turn in range(3):
            svc.add_message(chat_id="chat-1", role="user", content=f"q{turn}")
            if turn == 1:
                svc.add_message(chat_id="chat-1", role="system", content="checkpoint")
            svc.add_message(chat_id="chat-1", role="assistant", content=f"a{turn}")
        ids = {row.content: row.message_id for row in db.query(ChatMessage)}
    _prepared_route(monkeypatch, Session)
    if operation == "edit":
        target = {"message_index": 0, "message_id": ids["q2"]} if by_id else {"message_index": 4}
        call = reruns.edit_and_resend("chat-1", models.EditAndResendRequest(new_content="new", **target), user=_user())
    else:
        target = {"message_index": 1, "message_id": ids["a2"]} if by_id else {"message_index": 5}
        call = reruns.regenerate_message("chat-1", models.RegenerateRequest(**target), user=_user())
    asyncio.run(call)
    with Session() as db:
        kept = [row.content for row in db.query(ChatMessage).order_by(ChatMessage.chat_seq) if row.content]
    assert kept == ["q0", "a0", "q1", "checkpoint", "a1", "new" if operation == "edit" else "q2"]
    engine.dispose()


def test_a_message_of_another_chat_is_no_target(monkeypatch, tmp_path):
    from api.routes.v1.chats import reruns
    from core.chat.operations import schemas as models
    from core.foundation.db.models import ChatSession
    from fastapi import HTTPException

    engine, Session = _route_database(tmp_path)
    Base.metadata.create_all(engine)
    with Session() as db:
        db.add(ChatSession(chat_id="chat-2", user_id="user-1", title="other"))
        db.commit()
        svc = ChatService(db)
        svc.add_message(chat_id="chat-2", role="user", content="q")
        other = svc.add_message(chat_id="chat-2", role="assistant", content="a").message_id
    _prepared_route(monkeypatch, Session)
    with pytest.raises(HTTPException) as error:
        asyncio.run(reruns.regenerate_message(
            "chat-1", models.RegenerateRequest(message_index=0, message_id=other), user=_user()))
    assert error.value.status_code == 404
    engine.dispose()


@pytest.mark.parametrize("operation", ["edit", "regenerate"])
@pytest.mark.parametrize("override", [False, True])
def test_rerun_model_and_mode_survive_admission(monkeypatch, tmp_path, operation, override):
    from api.routes.v1.chats import reruns
    from core.foundation.db import engine as db_engine
    from core.chat.operations import schemas as models
    from core.chat.admission import session_context

    engine, Session = _route_database(tmp_path)
    Base.metadata.create_all(engine)
    saved = {"model_provider_id": "old-provider", "mode_slug": "turbo", "chat_mode": "fast"}
    expected = (
        {"model_provider_id": "selected-provider", "mode_slug": "standard", "chat_mode": "high"}
        if override
        else saved
    )
    with Session() as db:
        svc = ChatService(db)
        svc.add_message(chat_id="chat-1", role="user", content="question", extra_data=saved)
        svc.add_message(chat_id="chat-1", role="assistant", content="old answer")
    _patch_common_chat_route(monkeypatch)
    monkeypatch.setattr(db_engine, "SessionLocal", Session)
    monkeypatch.setattr(
        session_context,
        'resolve_selected_model_provider_id',
        lambda db, req, uid: req.model_provider_id,
    )

    async def start(run, turn_input):
        return run

    async def follow(*args, **kwargs):
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(admission, "start_run", start)
    monkeypatch.setattr(run_sse, "follow_run_as_sse", follow)
    options = expected if override else {}
    with Session() as db:
        if operation == "edit":
            asyncio.run(
                reruns.edit_and_resend(
                    "chat-1",
                    models.EditAndResendRequest(message_index=0, new_content="short", **options),
                    user=_user(),
                )
            )
        else:
            asyncio.run(
                reruns.regenerate_message(
                    "chat-1",
                    models.RegenerateRequest(message_index=1, **options),
                    user=_user(),
                )
            )
    with Session() as db:
        payload = db.query(ChatRun).one().request_payload
        assert {key: payload.get(key) for key in expected} == expected
        row = ChatService(db).get_message_by_index("chat-1", 0)
        assert {key: row.extra_data.get(key) for key in expected} == expected
    engine.dispose()
