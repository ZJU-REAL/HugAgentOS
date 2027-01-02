"""The Router and the worker claim when a commit gives them something to do, not on a fast poll."""

import asyncio
import threading
import time

import pytest
from core.foundation.db.models import ChatMessage, ChatSession, UserShadow
from core.foundation.infra import change_signal
from personal_agent import claim_signals  # noqa: F401 - registers the commit hooks
from personal_agent.constants import TASKS_SIGNAL, TURNS_SIGNAL
from personal_agent.conversation.router import scheduler
from personal_agent.models import (
    PersonalAgent,
    PersonalAssignment,
    PersonalFrontTurn,
    PersonalMessageInbox,
    PersonalMessageTask,
    PersonalWorkItem,
)
from personal_agent.worker import executor
from sqlalchemy import event
from tests.db_support import file_engine, session_factory
from tests.personal_agent_db_support import patch_pa_db

NEVER = 60  # the loops' own look never happens within a test


@pytest.fixture
def factory(monkeypatch, tmp_path):
    engine = file_engine(tmp_path / "pa.db")
    made = session_factory(engine)
    patch_pa_db(monkeypatch, made, scheduler, executor)
    monkeypatch.setattr("personal_agent.access.allowed", lambda db, uid: True)
    with made() as db:
        db.add_all([UserShadow(user_id="u", user_center_id="u", username="u"),
                    ChatSession(chat_id="pa_chat_1", user_id="u", title="Hugo")])
        db.flush()
        db.add(PersonalAgent(id="pa_1", user_id="u", chat_id="pa_chat_1", sandbox_session_id="pa_box_1", config={}))
        db.commit()
    made.statements = []
    event.listen(engine, "before_cursor_execute", lambda c, cur, sql, *a: made.statements.append(sql))
    yield made
    engine.dispose()


def say(db, ident):
    db.add(ChatMessage(message_id=ident, chat_id="pa_chat_1", role="user", content="hi"))
    db.flush()
    db.add(PersonalMessageInbox(message_id=ident, agent_id="pa_1", request_key=ident, payload={}))


def task(ident="t", status="queued"):
    return PersonalWorkItem(id=ident, agent_id="pa_1", request_key=ident, goal="g", checkpoint={}, status=status)


def moved(factory, write, commit=True):
    """The keys one transaction announces."""
    signals = {"TURNS": change_signal.watch(TURNS_SIGNAL), "TASKS": change_signal.watch(TASKS_SIGNAL)}
    with factory() as db:
        before = {name: signal.version for name, signal in signals.items()}
        write(db)
        db.flush()
        assert before == {name: signal.version for name, signal in signals.items()}  # not before the commit
        db.commit() if commit else db.rollback()
    return {name for name, signal in signals.items() if signal.version != before[name]}


def change(model, ident, **values):
    def write(db):
        row = db.get(model, ident)
        for key, value in values.items():
            setattr(row, key, value)

    return write


def test_only_commits_that_give_a_loop_something_to_claim_wake_it(factory):
    assert moved(factory, lambda db: say(db, "m")) == {"TURNS"}
    assert moved(factory, lambda db: say(db, "undone"), commit=False) == set()
    assert moved(factory, change(PersonalMessageInbox, "m", status="claimed")) == set()

    turn = PersonalFrontTurn(id="turn", agent_id="pa_1", chat_id="pa_chat_1", status="running", reply_ids=[])
    assert moved(factory, lambda db: db.add(turn)) == set()
    assert moved(factory, change(PersonalFrontTurn, "turn", lease_until=1.0)) == set()
    assert moved(factory, change(PersonalFrontTurn, "turn", status="done")) == {"TURNS"}

    assert moved(factory, lambda db: db.add(task())) == {"TASKS"}
    assert moved(factory, change(PersonalWorkItem, "t", status="running")) == set()
    assert moved(factory, lambda db: db.get(PersonalWorkItem, "t").requeue()) == {"TASKS"}
    link = PersonalMessageTask(message_id="m", work_item_id="t", relation="update")
    assert moved(factory, lambda db: db.add(link)) == {"TASKS"}
    slot = PersonalAssignment(id="a", work_item_id="t", agent_id="pa_1", chat_id="c", status="running")
    assert moved(factory, lambda db: db.add(slot)) == set()
    assert moved(factory, change(PersonalAssignment, "a", status="ended")) == {"TASKS"}

    assert moved(factory, change(PersonalAgent, "pa_1", config={"timezone": "UTC"})) == set()
    assert moved(factory, change(PersonalAgent, "pa_1", config={"concurrency": 1})) == {"TASKS"}
    assert moved(factory, change(PersonalAgent, "pa_1", status="paused")) == {"TURNS", "TASKS"}


async def until(condition, seconds=3.0):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "timed out"
        await asyncio.sleep(0.01)


async def commit_elsewhere(factory, write):
    """A request in another thread commits."""
    def work():
        with factory() as db:
            write(db)
            db.commit()

    thread = threading.Thread(target=work)
    thread.start()
    await asyncio.to_thread(thread.join)


async def stopped(running):
    running.cancel()
    await asyncio.gather(running, return_exceptions=True)


def end_turn(factory, turn_id):
    with factory() as db:
        turn = db.get(PersonalFrontTurn, turn_id)
        turn.status = "done"
        for row in db.query(PersonalMessageInbox).filter_by(turn_id=turn_id):
            row.status = "done"
        db.commit()


async def test_the_router_sleeps_until_a_message_arrives_and_takes_the_next_when_a_turn_ends(factory, monkeypatch):
    monkeypatch.setattr(scheduler, "IDLE_SEC", NEVER)
    started, release = [], asyncio.Event()

    async def run(turn_id, owner, execute=None):
        started.append(turn_id)
        await release.wait()
        await asyncio.to_thread(end_turn, factory, turn_id)

    monkeypatch.setattr(scheduler, "run", run)
    running = asyncio.create_task(scheduler.loop("w"))
    try:
        await until(lambda: factory.statements)
        await asyncio.sleep(0.2)
        factory.statements.clear()
        await asyncio.sleep(1)
        assert factory.statements == []  # idle: nothing is asked

        await commit_elsewhere(factory, lambda db: say(db, "first"))
        await until(lambda: len(started) == 1)
        await commit_elsewhere(factory, lambda db: say(db, "second"))
        await asyncio.sleep(0.2)
        assert len(started) == 1  # one Turn per owner at a time
        release.set()
        await until(lambda: len(started) == 2)
    finally:
        await stopped(running)


async def test_a_full_router_takes_waiting_work_as_soon_as_a_place_is_free(factory, monkeypatch):
    """The commit that ends a Turn comes before its task has left the loop's list."""
    monkeypatch.setattr(scheduler, "IDLE_SEC", NEVER)
    monkeypatch.setattr(scheduler, "PARALLEL_OWNERS", 1)
    started = []

    async def run(turn_id, owner, execute=None):
        started.append(turn_id)
        await asyncio.to_thread(end_turn, factory, turn_id)
        await asyncio.sleep(0.2)

    monkeypatch.setattr(scheduler, "run", run)
    running = asyncio.create_task(scheduler.loop("w"))
    try:
        await commit_elsewhere(factory, lambda db: say(db, "first"))
        await until(lambda: len(started) == 1)
        await commit_elsewhere(factory, lambda db: say(db, "second"))
        await until(lambda: len(started) == 2)
    finally:
        await stopped(running)


async def test_the_router_still_finds_a_turn_whose_process_died(factory, monkeypatch):
    monkeypatch.setattr(scheduler, "IDLE_SEC", 0.3)
    started = []

    async def run(turn_id, owner, execute=None):
        started.append(turn_id)
        await asyncio.to_thread(end_turn, factory, turn_id)

    monkeypatch.setattr(scheduler, "run", run)
    with factory() as db:
        db.add(PersonalFrontTurn(id="lost", agent_id="pa_1", chat_id="pa_chat_1", status="running", owner="dead",
                                 lease_until=time.time() + 0.5, reply_ids=[]))
        db.commit()
    running = asyncio.create_task(scheduler.loop("w"))
    try:
        await until(lambda: started == ["lost"])
    finally:
        await stopped(running)


async def test_the_worker_claims_a_queued_task_at_once_and_does_not_ask_while_idle(factory, monkeypatch):
    monkeypatch.setattr(executor, "CLAIM_INTERVAL_SEC", NEVER)
    worker, claims, launched = executor.Executor(), [], []

    async def nothing(*_args):
        pass

    async def launch(ident):
        launched.append((ident, time.monotonic()))

    real = worker.claim
    monkeypatch.setattr(worker, "claim", lambda: claims.append(1) or real())
    monkeypatch.setattr(worker, "launch", launch)
    monkeypatch.setattr(worker, "step", nothing)
    monkeypatch.setattr(executor.computer_wait, "resume_available", nothing)
    running = asyncio.create_task(worker.loop())
    try:
        await until(lambda: claims)
        await asyncio.sleep(0.2)
        claims.clear()
        await asyncio.sleep(1.5)
        assert claims == []
        await commit_elsewhere(factory, lambda db: db.add(task()))
        committed = time.monotonic()
        await until(lambda: launched)
        assert launched[0][1] - committed < 0.5  # not at the next step, a second later
    finally:
        await stopped(running)
