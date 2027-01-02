"""Route-level concurrency proof for POST /v1/agents/responses admission."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import api.routes.v1.agent_responses as agent_responses
import api.transports.run_sse as run_sse
import core.chat.admission.session_context as chat_session_context
import core.chat.plans.progress as plan_progress
import core.chat.sharing.public_links as chat_public
import core.chat.worker.launch as runtime_admission
import core.foundation.db.engine as db_engine
from core.runs import control
import pytest
from api.routes.v1.agent_responses import agent_response
from core.chat.schemas import ChatRequest, ChatResponse
from core.chat.admission.sequencer import ChatSequencer
from core.foundation.db.models import ChatMessage, ChatRun, ChatSession
from fastapi import HTTPException
from tests.api.conftest import (
    patch_common_chat_route as _patch_common_chat_route,
    route_database as _route_database,
    route_user as _user,
)


def _setup_route(monkeypatch, tmp_path, db_name: str):
    engine, Session = _route_database(tmp_path, db_name)
    _patch_common_chat_route(monkeypatch)
    monkeypatch.setattr(db_engine, "SessionLocal", Session)
    monkeypatch.setattr(chat_session_context, "load_accepted_messages", lambda *_args: [])
    return engine, Session


@pytest.mark.parametrize("transports", [(True, True), (False, False), (True, False)])
def test_concurrent_requests_have_one_durable_winner(monkeypatch, tmp_path, transports):
    engine, Session = _setup_route(monkeypatch, tmp_path, "stream.db")

    async def fake_start_run(run, turn_input):
        return run

    async def empty_follow(_run_id, *, chat_id):
        if False:  # pragma: no cover - makes this an async generator
            yield chat_id

    async def accepted_json(_run_id, *, chat_id, message_id):
        return ChatResponse(chat_id=chat_id, response="accepted", timestamp="now")

    monkeypatch.setattr(runtime_admission, "start_run", fake_start_run)
    monkeypatch.setattr(run_sse, "follow_run_as_sse", empty_follow)
    monkeypatch.setattr(agent_responses, "_wait_response", accepted_json)

    barrier = Barrier(2)
    original_accept = ChatSequencer.accept_main_run

    def gated_accept(self, **kwargs):
        barrier.wait()
        return original_accept(self, **kwargs)

    monkeypatch.setattr(ChatSequencer, "accept_main_run", gated_accept)
    user = _user()

    def send(label):
        try:
            req = ChatRequest(chat_id="chat-1", message=label, stream=transports[label == "second"])
            return "accepted", asyncio.run(agent_response(req, user=user))
        except HTTPException as exc:
            return "busy", exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(send, ("first", "second")))

    assert sorted(kind for kind, _result in outcomes) == ["accepted", "busy"]
    busy = next(result for kind, result in outcomes if kind == "busy")
    assert busy.status_code == 409 and busy.detail["code"] == "chat_busy"
    with Session() as db:
        message = db.query(ChatMessage).filter_by(role="user").one()
        reply = db.query(ChatMessage).filter_by(role="assistant").one()
        run = db.query(ChatRun).one()
        assert (reply.message_id, reply.content) == (run.message_id, "")
        assert busy.detail["active_run"] == {
            "run_id": run.run_id,
            "message_id": run.message_id,
            "status": "pending",
        }
        assert message.message_id == run.user_message_id
        assert (message.chat_seq, run.assistant_chat_seq) == (1, 2)
        assert db.get(ChatSession, "chat-1").next_message_seq == 3
    engine.dispose()


def test_a_visitors_first_message_names_the_chat_and_drops_the_old_plan(monkeypatch, tmp_path):
    engine, Session = _setup_route(monkeypatch, tmp_path, "visitor.db")
    with Session() as db:
        db.get(ChatSession, "chat-1").extra_data = {plan_progress.PLAN_KEY: {"steps": []}}
        db.commit()
    monkeypatch.setattr(chat_public, "visitor_approval_mode", lambda _db, _user, mode: mode)
    monkeypatch.setattr(chat_public, "validate_visitor_attachments", lambda *_args: None)
    monkeypatch.setattr(chat_session_context, "ensure_chat_session", lambda *_args, **_kwargs: None)

    async def fake_start_run(run, turn_input):
        return run

    async def accepted_json(_run_id, *, chat_id, message_id):
        return ChatResponse(chat_id=chat_id, response="accepted", timestamp="now")

    monkeypatch.setattr(runtime_admission, "start_run", fake_start_run)
    monkeypatch.setattr(agent_responses, "_wait_response", accepted_json)
    visitor = _user().model_copy(update={"public_chat_visitor": "v1"})
    asyncio.run(agent_response(ChatRequest(chat_id="chat-1", message="first words"), user=visitor))
    with Session() as db:
        chat = db.get(ChatSession, "chat-1")
        assert (chat.title, chat.extra_data) == ("first words", {"public_chat_title_set": True})
    engine.dispose()


def test_non_stream_send_uses_reserved_sequences_and_releases_writer(monkeypatch, tmp_path):
    engine, Session = _setup_route(monkeypatch, tmp_path, "send-success.db")

    def load_after_accept(service, _run):
        stored = service.db.query(ChatMessage).filter_by(role="user").one()
        assert (stored.role, stored.chat_seq, stored.content) == ("user", 1, "hello")
        return [{"role": "user", "content": stored.content}]

    monkeypatch.setattr(chat_session_context, "load_accepted_messages", load_after_accept)
    launched: dict = {}

    async def fake_start_run(run, turn_input):
        launched.update(vars(turn_input), run_id=run.run_id, message_id=run.message_id)
        return run

    async def fake_wait_run(_run_id):
        with Session() as worker_db:
            # 助手行在接纳时已经存在；worker 只是把它定稿。
            reply = worker_db.get(ChatMessage, launched["message_id"])
            reply.content = "world"
            reply.extra_data = {
                "route": "main",
                "is_markdown": False,
                "sources": [],
                "artifacts": [],
                "warnings": [],
            }
            run = worker_db.get(ChatRun, launched["run_id"])
            run.status, run.writer_slot = "completed", None
            worker_db.commit()
        return SimpleNamespace(status="completed", error_message=None)

    monkeypatch.setattr(runtime_admission, "start_run", fake_start_run)
    monkeypatch.setattr(control, "wait_run", fake_wait_run, raising=False)

    response = asyncio.run(agent_response(ChatRequest(chat_id="chat-1", message="hello"), user=_user()))

    assert response.response == "world"
    assert launched["raw_user_message"] == "hello"
    with Session() as db:
        assert [
            (row.role, row.chat_seq, row.content)
            for row in db.query(ChatMessage).order_by(ChatMessage.chat_seq)
        ] == [("user", 1, "hello"), ("assistant", 2, "world")]
        run = db.query(ChatRun).one()
        assert (run.status, run.writer_slot, run.user_chat_seq, run.assistant_chat_seq) == (
            "completed",
            None,
            1,
            2,
        )
    engine.dispose()


@pytest.mark.parametrize(
    "terminal,code",
    [("cancelled", "run_cancelled"), ("needs_attention", "run_needs_attention")],
)
def test_json_wait_preserves_non_success_terminal_state(monkeypatch, terminal, code):
    record = SimpleNamespace(status=terminal, error_message=None)

    async def wait(_run_id):
        return record

    monkeypatch.setattr(control, "wait_run", wait)
    with pytest.raises(HTTPException) as raised:
        asyncio.run(agent_responses._wait_response("run-1", chat_id="chat-1", message_id="message-1"))
    assert raised.value.status_code == 409
    assert raised.value.detail["code"] == code
    assert record.status == terminal
