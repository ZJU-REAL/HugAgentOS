"""Writers of one chat's shared state do not undo each other, and nothing they promised is lost."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from api.routes.v1 import chat_shares
from core.foundation.auth.backend import UserContext, get_current_user
from core.chat.plans import progress as plan_progress
from core.chat.sessions import references
from core.chat.sharing import store as share_store
from core.chat.evaluation import feedback as evaluation
from core.chat.modes.service import ChatModeService
from core.chat.modes.router import current_mode_slug
from core.chat.admission.session_context import ChatBinding, ensure_chat_session
from core.chat.admission.sequencer import ChatBusyError, ChatSequencer
from core.chat.service import ChatService
from core.chat.constants import ADOPT, REJECT
from core.foundation.db.json_merge import merge_json
from core.foundation.db.models import ChatMessage, ChatMode, ChatRun, ChatSession, Job, MessageFeedback, UserShadow
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.orm import sessionmaker
from tests.db_support import share_factory


@pytest.fixture
def sessions(db_session, monkeypatch):
    factory = sessionmaker(bind=db_session.get_bind())
    with factory() as db:
        db.add_all([UserShadow(user_id="u1", username="One"), UserShadow(user_id="u2", username="Two")])
        db.flush()
        db.add(ChatSession(chat_id="c", user_id="u1", title="Chat", extra_data={"kept": 1}))
        db.commit()
    share_factory(monkeypatch, factory)
    monkeypatch.setattr(plan_progress, "SessionLocal", factory)
    return factory


def _metadata(sessions):
    with sessions() as db:
        return db.get(ChatSession, "c").extra_data


# ── metadata ────────────────────────────────────────────────────────────────────────────────


def _plan(_db, _session):
    plan_progress.save_plan_progress("c", {"title": "p", "steps": [{"title": "s"}]})


def _rename(db, _session):
    ChatService(db).update_session("c", "u1", {"extra_data": {"title_manually_set": True}})


def _ensure(db, _session):
    ChatService(db).ensure_session("c", "u1", extra_data={"site_chat": True})


def _first_message(db, _session):
    ensure_chat_session(ChatService(db), "c", "u1", "hi", ChatBinding(agent_id="agent"))


def _digest(db, _session):
    references._store_digest(db, "c", "digest", 3)


def _task_memory(_db, _session):
    from core.memory.context import MemoryContext
    from core.memory.writing.writers import _write_session_task

    ctx = MemoryContext(user_id="u1", chat_id="c", write_enabled=True)
    asyncio.run(_write_session_task({"session_task": {"goal": "g"}}, ctx))


@pytest.mark.parametrize(
    "write, key",
    [(_plan, "plan_progress"), (_rename, "title_manually_set"), (_ensure, "site_chat"),
     (_first_message, "agent_id"), (_digest, references.DIGEST_CACHE_KEY), (_task_memory, "session_memory")],
)
def test_a_metadata_write_keeps_what_another_request_stores_meanwhile(sessions, write, key):
    """Whatever the writer read first, the other request commits right before it writes."""
    if sessions.kw["bind"].dialect.name == "postgresql":
        pytest.skip("a writer that locked the row cannot be overtaken there")
    interrupted = []

    @event.listens_for(sessions.kw["bind"], "before_cursor_execute")
    def other_request(_conn, _cursor, sql, *_args):
        if sql.startswith("UPDATE chat_sessions") and not interrupted:
            interrupted.append(sql)
            with sessions() as other:
                merge_json(other, ChatSession.extra_data, ChatSession.chat_id == "c", {"written_meanwhile": True})
                other.commit()

    try:
        with sessions() as db:
            write(db, None)
    finally:
        event.remove(sessions.kw["bind"], "before_cursor_execute", other_request)
    assert interrupted
    stored = _metadata(sessions)
    assert stored["written_meanwhile"] and stored["kept"] == 1 and stored[key]


def test_a_plan_is_settled_and_cleared_without_touching_other_keys(sessions):
    _plan(None, None)
    plan_progress.settle_plan_progress("c")
    assert _metadata(sessions)["plan_progress"]["settled"] is True
    for _ in range(2):
        with sessions() as db:
            plan_progress.clear_plan_progress(db, "c")
            db.commit()
    assert _metadata(sessions) == {"kept": 1}


# ── a finished job's wake ───────────────────────────────────────────────────────────────────


@pytest.fixture
def job(sessions, monkeypatch):
    import core.capabilities.catalog.resolver as resolver
    import core.chat.worker.launch as admission

    started = []

    async def start_run(_run, turn_input):
        started.append(turn_input.raw_user_message)

    monkeypatch.setattr(resolver, "resolve_all_runtime_enabled", lambda *_a: (None, None, None))
    monkeypatch.setattr(admission, "start_run", start_run)
    with sessions() as db:
        db.add(Job(job_id="j", user_id="u1", chat_id="c", name="batch", status="completed", script_path="/s",
                   script_text="x", sandbox_session_id="c", extra_data={"start_params": {"wake_on_finish": True}}))
        db.commit()
    return started


def _end_run(sessions):
    with sessions() as db:
        db.query(ChatRun).update({"status": "completed", "writer_slot": None})
        db.commit()


def test_a_job_ending_while_the_chat_is_busy_wakes_it_when_that_turn_ends(sessions, job):
    from core.chat.worker import job_wakeup

    with sessions() as db:
        ChatSequencer(db).accept_main_run(chat_id="c", user_id="u1", user_content="hi", request_payload={})
    assert asyncio.run(job_wakeup.wake_on_job_finish("j")) is False and job == []
    asyncio.run(job_wakeup.deliver_owed_wakes("c"))
    assert job == []  # Still busy.
    _end_run(sessions)
    asyncio.run(job_wakeup.deliver_owed_wakes("c"))
    assert len(job) == 1
    with sessions() as db:
        metadata = db.get(Job, "j").extra_data
        assert metadata["woken_at"] is True and "wake_pending" not in metadata
    _end_run(sessions)
    asyncio.run(job_wakeup.deliver_owed_wakes("c"))
    assert asyncio.run(job_wakeup.wake_on_job_finish("j")) is False
    assert len(job) == 1


def test_the_turn_that_ends_between_the_refusal_and_the_note_is_not_missed(sessions, job, monkeypatch):
    from core.chat.worker import job_wakeup

    with sessions() as db:
        ChatSequencer(db).accept_main_run(chat_id="c", user_id="u1", user_content="hi", request_payload={})
    owe = job_wakeup._owe_wake

    def ends_first(db, job_id, **kwargs):
        _end_run(sessions)
        owe(db, job_id, **kwargs)

    monkeypatch.setattr(job_wakeup, "_owe_wake", ends_first)
    assert asyncio.run(job_wakeup.wake_on_job_finish("j")) is True and len(job) == 1


def test_a_second_caller_refused_by_the_wake_run_itself_does_not_repeat_it(sessions, job, monkeypatch):
    from core.chat.worker import job_wakeup

    target = job_wakeup._finish_wake_target

    def other_caller_first(db, job_id):
        found = target(db, job_id)
        monkeypatch.setattr(job_wakeup, "_finish_wake_target", target)
        with sessions() as other:
            ChatSequencer(other).accept_main_run(
                chat_id="c", user_id="u1", user_content="wake", request_payload={},
                on_accept=lambda tx, _run: job_wakeup._mark_woken(tx, job_id),
            )
        return found

    monkeypatch.setattr(job_wakeup, "_finish_wake_target", other_caller_first)
    assert asyncio.run(job_wakeup.wake_on_job_finish("j")) is False
    _end_run(sessions)
    asyncio.run(job_wakeup.deliver_owed_wakes("c"))
    assert job == []


def test_a_wake_whose_run_never_started_is_still_owed(sessions, job, monkeypatch):
    import core.chat.worker.launch as admission
    from core.chat.worker import job_wakeup

    working = admission.start_run

    async def broken(run, _turn_input):
        await admission.run_in_session(admission._abandon, run.run_id, "no worker")
        raise RuntimeError("no worker")

    monkeypatch.setattr(admission, "start_run", broken)
    assert asyncio.run(job_wakeup.wake_on_job_finish("j")) is False
    monkeypatch.setattr(admission, "start_run", working)
    asyncio.run(job_wakeup.deliver_owed_wakes("c"))
    assert len(job) == 1


# ── rewriting a turn that is being committed ────────────────────────────────────────────────


def test_rewriting_while_a_run_writes_is_refused_before_anything_is_deleted(sessions):
    with sessions() as db:
        first = ChatSequencer(db).accept_main_run(chat_id="c", user_id="u1", user_content="hi", request_payload={})
        message_id, seq = first.user_message.message_id, first.user_message.chat_seq
    statements = []
    with sessions() as db:
        event.listen(db.get_bind(), "before_cursor_execute", lambda _c, _u, sql, *_a: statements.append(sql))
        with pytest.raises(ChatBusyError):
            ChatSequencer(db).accept_replacement_user_run(
                chat_id="c", user_id="u1", target_user_message_id=message_id, delete_from_chat_seq=seq,
                user_content="edited", request_payload={},
            )
    assert not any(sql.startswith("DELETE FROM chat_messages") for sql in statements)


# ── one evaluation per user and answer ──────────────────────────────────────────────────────


def test_two_simultaneous_evaluations_leave_one_row(sessions, monkeypatch):
    with sessions() as db:
        db.add(ChatMessage(message_id="m", chat_id="c", role="assistant", content="a"))
        db.commit()
        db.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS once ON message_feedback (message_id, user_id)"))
        db.commit()

    def save(db, verdict):
        return evaluation.save_feedback(
            db, message_id="m", chat_id="c", user_id="u1", verdict=verdict, reasons=[], comment=None
        )

    with sessions() as db:
        begin_nested = db.begin_nested

        def other_first():
            with sessions() as other:
                save(other, ADOPT)
            return begin_nested()

        monkeypatch.setattr(db, "begin_nested", other_first)
        assert save(db, REJECT).verdict == REJECT
    with sessions() as db:
        db.execute(text("DROP INDEX once"))
        db.commit()
        assert [row.verdict for row in db.query(MessageFeedback)] == [REJECT]


# ── shares ──────────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def shares(monkeypatch):
    monkeypatch.setattr(share_store, "_use_memory_share_store", lambda: True)
    for store in ("_MEMORY_SHARE_PAYLOADS", "_MEMORY_SHARE_METADATA", "_MEMORY_SHARE_VIEWS", "_MEMORY_SHARE_HISTORY"):
        monkeypatch.setattr(share_store, store, {})
    app = FastAPI()
    app.include_router(chat_shares.router)
    app.dependency_overrides[get_current_user] = lambda: UserContext(user_id="u1", username="One", user_center_id="u1")
    client = TestClient(app, raise_server_exceptions=False)
    body = {"chat_id": "c", "items": [{"role": "user", "content": "x"}], "include_tool_calls": False, "include_files": False}
    return client, client.post("/v1/chat-shares", json=body).json()["data"]["share_id"]


def test_a_visit_overlapping_the_revocation_does_not_reopen_the_share(shares, monkeypatch):
    client, share_id = shares
    assert client.get(f"/v1/chat-shares/{share_id}").status_code == 200
    count = share_store.count_view

    async def revoked_meanwhile(sid):
        metadata = json.loads(await share_store.get_metadata(sid))
        await share_store.set_metadata(sid, {**metadata, "revoked": True})
        await count(sid)

    monkeypatch.setattr(share_store, "count_view", revoked_meanwhile)
    client.get(f"/v1/chat-shares/{share_id}")
    assert asyncio.run(share_store.load_open_payload(share_id)) is None
    (record,) = client.get("/v1/chat-shares").json()["data"]["items"]
    assert (record["view_count"], record["revoked"]) == (2, True)


# ── reading only what is needed ─────────────────────────────────────────────────────────────


def test_reference_search_is_literal_and_reads_only_the_users_chats(sessions):
    with sessions() as db:
        db.add_all([
            ChatSession(chat_id="mine", user_id="u1", title="A"), ChatSession(chat_id="theirs", user_id="u2", title="B"),
        ])
        db.flush()
        db.add_all([
            ChatMessage(message_id="1", chat_id="mine", role="user", content="done 100% Violet"),
            ChatMessage(message_id="2", chat_id="theirs", role="user", content="violet"),
            ChatMessage(message_id="3", chat_id="c", role="system", content="violet"),
        ])
        db.commit()

        def found(query):
            return [row.chat_id for row in references.list_referencable_sessions(db, "u1", query=query)]

        assert found("violet") == ["mine"] == found("0%") == found("%")
        assert found("_") == [] and found("chat") == ["c"]


def test_the_previous_mode_is_read_without_the_message_metadata(sessions):
    with sessions() as db:
        db.add_all([
            ChatMessage(message_id="old", chat_id="c", role="assistant", content="", extra_data={
                "run_id": "r1", "intent_route": {"mode_slug": "turbo"}, "segments": ["long"]}),
            ChatMessage(message_id="now", chat_id="c", role="assistant", content="", extra_data={"run_id": "r2"}),
        ])
        db.commit()
        statements = []
        event.listen(db.get_bind(), "before_cursor_execute", lambda _c, _u, sql, *_a: statements.append(sql))
        assert current_mode_slug(db, "c", {"run_id": "r2"}) == "turbo"
        assert not any("metadata AS" in sql for sql in statements)


def test_first_visitors_seed_the_builtin_modes_once(sessions, monkeypatch):
    with sessions() as db:
        service = ChatModeService(db)
        add = service._add_missing_builtins

        def other_first(existing):
            with sessions() as other:
                ChatModeService(other).ensure_builtins()
            add(existing)

        monkeypatch.setattr(service, "_add_missing_builtins", other_first)
        service.ensure_builtins()
        assert db.query(ChatMode).filter(ChatMode.owner_user_id.is_(None)).count() == 2


def test_a_visitors_first_approval_choice_survives_a_simultaneous_one(sessions):
    from core.chat.sharing import public_links as public

    visitor = SimpleNamespace(api_key_id="k", public_chat_visitor="v", user_id="u1")
    with sessions() as db:
        assert public.visitor_approval_mode(db, visitor, "ask") == "ask"
        public.set_visitor_approval_mode(db, visitor, "auto")
        public.set_visitor_approval_mode(db, visitor, "ask")
    with sessions() as db:
        assert public.visitor_approval_mode(db, visitor) == "ask"
