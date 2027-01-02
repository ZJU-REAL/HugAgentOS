"""The order in which Personal Agent transactions take their row locks (agent, Assignment, task, conversation),
on a real PostgreSQL: SQLite has no row locks. Opt in with PA_LOCKS_TEST_DATABASE_URL, a throwaway database
whose name starts with pa_locks_test.

Each test stops one real transaction right after it took its first lock, lets the other one run until it has
finished or waits, and then goes on. A wrong order ends in "deadlock detected"."""

import os
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from core.foundation.db.models import ChatMessage, ChatSession, UserShadow
from core.foundation.infra.time import utc_now
from personal_agent import access
from personal_agent.context import AgentContext
from personal_agent.conversation import message_routing
from personal_agent.conversation.router import scheduler
from personal_agent.models import (
    PersonalAgent, PersonalAssignment, PersonalDevice, PersonalMessageInbox, PersonalWorkItem,
)
from personal_agent.sessions import session_queue, session_watch
from personal_agent.tasks import task_ops
from personal_agent.worker import executor as executor_module
from personal_agent.worker import settle
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from tests.db_support import session_factory

# Long enough for the other transaction to finish or to be waiting for a lock.
_PAUSE_SEC = 0.6


@pytest.fixture(scope="module")
def engine():
    url = os.getenv("PA_LOCKS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Requires a throwaway PostgreSQL via PA_LOCKS_TEST_DATABASE_URL")
    parsed = make_url(url)
    assert parsed.get_backend_name() == "postgresql" and parsed.database.startswith("pa_locks_test"), "Never use a business database"
    from core.foundation.db.engine import Base
    import integrations.channels.models, integrations.email.models  # noqa: E401,F401

    engine = create_engine(url, pool_size=10, connect_args={"options": "-c lock_timeout=8000 -c deadlock_timeout=200"})
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def world(engine, monkeypatch):
    factory = session_factory(engine)
    factory.configure(autoflush=False)  # as in production
    monkeypatch.setattr("core.foundation.db.engine.SessionLocal", factory)
    for name, module in list(sys.modules.items()):
        if name.startswith("personal_agent.") and hasattr(module, "SessionLocal"): monkeypatch.setattr(module, "SessionLocal", factory)
    monkeypatch.setattr(access, "allowed", lambda *_: True)
    monkeypatch.setattr("personal_agent.identity.service.IdentityService.ensure", lambda self: self.view())
    with factory() as db:
        for table in ("personal_front_turns", "personal_message_inbox", "personal_assignments", "personal_work_items"):
            db.execute(text("DELETE FROM " + table))
        db.commit()
    return SimpleNamespace(sessions=factory)


def person(world):
    ident = uuid.uuid4().hex[:8]
    uid, agent, chat = "u" + ident, "pa_" + ident, "pa_chat_" + ident
    with world.sessions() as db:
        db.add(UserShadow(user_id=uid, user_center_id=uid, username=uid))
        db.flush()
        db.add(ChatSession(chat_id=chat, user_id=uid, title="H"))
        db.flush()
        db.add(PersonalAgent(id=agent, user_id=uid, chat_id=chat, sandbox_session_id="box" + ident, config={}))
        db.commit()
    return SimpleNamespace(uid=uid, agent=agent, chat=chat)


def add_task(world, owner, status="running", lease=90, assignment=False, **checkpoint):
    ident = "pa_task_" + uuid.uuid4().hex
    with world.sessions() as db:
        db.add(PersonalWorkItem(id=ident, agent_id=owner.agent, request_key=ident, goal="目标", status=status, run_id=ident[-20:],
            owner="w", lease_until=time.time() + lease, checkpoint={"source_chat_id": owner.chat, **checkpoint}))
        db.flush()
        if assignment:
            db.add(PersonalAssignment(id=ident[-20:], work_item_id=ident, agent_id=owner.agent, chat_id=owner.chat,
                                      status="running", owner="w", lease_until=time.time() + lease))
        db.commit()
    return ident


def together(first, second):
    """Run first(pause) and second() side by side. first calls pause() once it holds a lock: second
    starts then. Returns both results; an exception of either is raised."""
    holds = threading.Event()

    def pause():
        if holds.is_set(): return
        holds.set()
        time.sleep(_PAUSE_SEC)

    def late():
        assert holds.wait(5), "The first transaction never took its lock"
        return second()

    with ThreadPoolExecutor(2) as pool:
        one, two = pool.submit(first, pause), pool.submit(late)
        return one.result(20), two.result(20)


def say(world, owner, intent="auto", ids=(), content="好"):
    with world.sessions() as db:
        return message_routing.admit(AgentContext(db, owner.uid), content, uuid.uuid4().hex, None, list(ids), intent)


def status(world, ident):
    with world.sessions() as db: return db.get(PersonalWorkItem, ident).status


def lock_task(db, ident):
    return db.scalar(select(PersonalWorkItem).where(PersonalWorkItem.id == ident).with_for_update(key_share=True))


@pytest.mark.parametrize("intent", ["cancel", "pause", "update", "approve", "auto"])
@pytest.mark.parametrize("ending", ["fails", "completes"])
def test_a_task_ends_while_its_user_writes(world, intent, ending):
    owner = person(world)
    ident = add_task(world, owner, pending_approval={"id": "a", "action": {"kind": "email.send"}})

    def worker(pause):
        with world.sessions() as db:
            row = lock_task(db, ident)
            pause()
            if ending == "fails": settle.fail(db, row, "模型错误")
            else: AgentContext(db, owner.uid).tasks.complete(ident, "结果", dict(row.checkpoint), owner="w")
            db.commit()

    def user():
        try: say(world, owner, intent, [ident] if intent != "auto" else [])
        except ValueError: pass  # the task had already ended

    together(worker, user)
    assert status(world, ident) != "running" or intent in ("update", "approve")


@pytest.mark.parametrize("intent", ["cancel", "update"])
def test_a_user_writes_while_the_task_ends(world, monkeypatch, intent):
    """The same meeting, with the user's message first: it must not hold the conversation while it waits for the task."""
    owner = person(world)
    ident = add_task(world, owner)
    original, reached = AgentContext(None, owner.uid).conversation.__class__.append, {}

    def user(pause):
        def append(self, *args, **kwargs):
            message = original(self, *args, **kwargs)
            if threading.current_thread() is reached["thread"]: pause()
            return message
        reached["thread"] = threading.current_thread()
        monkeypatch.setattr("personal_agent.conversation.service.ConversationService.append", append)
        try: return say(world, owner, intent, [ident])
        except ValueError: return None

    def worker():
        with world.sessions() as db:
            row = lock_task(db, ident)
            if row.status == "running": settle.fail(db, row, "模型错误")
            db.commit()

    together(user, worker)


def test_a_watched_run_is_reported_while_the_user_writes(world, monkeypatch):
    from personal_agent.conversation.router import triggers

    owner = person(world)
    ident = add_task(world, owner, status="completed")
    enqueue = triggers.enqueue

    def watcher(pause):
        me = threading.current_thread()

        def held(*args, **kwargs):
            if threading.current_thread() is me: pause()
            return enqueue(*args, **kwargs)
        monkeypatch.setattr(triggers, "enqueue", held)
        session_watch.report(ident, owner.agent, "r1", "run:r1", "ended")

    together(watcher, lambda: say(world, owner))
    with world.sessions() as db:
        assert db.query(PersonalMessageInbox).filter_by(agent_id=owner.agent).count() == 2


def test_a_reply_links_its_task_while_that_task_ends(world):
    """The turn's settlement holds the conversation and adds a row that references the task."""
    owner = person(world)
    ident = add_task(world, owner)

    def turn(pause):
        with world.sessions() as db:
            svc = AgentContext(db, owner.uid)
            message = svc.conversation.append(svc.identity.agent(), "assistant", "好的", None)
            pause()
            task_ops.link(db, message.message_id, ident, "status")
            db.commit()

    def worker():
        with world.sessions() as db:
            settle.fail(db, AgentContext(db, owner.uid).tasks.get(ident, lock=True), "模型错误")
            db.commit()

    together(turn, worker)
    assert status(world, ident) == "failed"


def test_two_messages_name_the_same_tasks_in_another_order(world, monkeypatch):
    """The agent's row serializes one owner's messages; a direct cancel of the tasks does not take it."""
    owner = person(world)
    one, two = sorted([add_task(world, owner), add_task(world, owner)])

    def direct(pause):
        with world.sessions() as db:
            lock_task(db, one)
            pause()
            lock_task(db, two)
            db.commit()

    together(direct, lambda: say(world, owner, "cancel", [two, one]))
    assert (status(world, one), status(world, two)) == ("cancelled", "cancelled")


def test_recovery_settles_two_tasks_while_the_user_stops_the_second(world, monkeypatch):
    owner = person(world)
    dead = [add_task(world, owner, lease=-5, assignment=True, auto_resumes=9) for _ in range(2)]
    restarted, done = settle.restarted, []

    def recover(pause):
        def held(db, asg, task):
            restarted(db, asg, task)
            done.append(task.id)
            pause()
        monkeypatch.setattr(settle, "restarted", held)
        executor_module.Executor().recover()

    def user():
        [other] = [ident for ident in dead if ident not in done[:1]]
        say(world, owner, "cancel", [other])

    together(recover, user)
    assert {status(world, ident) for ident in dead} <= {"waiting", "cancelled"}


def test_a_session_operation_is_queued_while_a_screenshot_of_that_computer_is_delivered(world):
    from personal_agent.delivery import delivery_resources

    owner = person(world)
    ident = add_task(world, owner)
    with world.sessions() as db:
        db.add(PersonalDevice(id="dev" + owner.uid, user_id=owner.uid, name="Mac", platform="macos", secret_hash="x", sessions_enabled=1,
            capabilities=["hugagent.sessions", "read"], last_seen=time.time(), control_enabled=1))
        db.commit()
    target = "device:dev" + owner.uid

    def deliver(pause):
        with world.sessions() as db:
            lock_task(db, ident)
            pause()
            delivery_resources.device_scope(db, owner.uid, target)

    def submit():
        with world.sessions() as db:
            return session_queue.submit(db, owner.uid, target, "chat.list", {}, "k", ident, ident[-20:])

    assert together(deliver, submit)[1]["status"] == "queued"


def test_locking_a_task_leaves_the_agent_and_new_references_free(world):
    owner = person(world)
    ident = add_task(world, owner)
    with world.sessions() as db, world.sessions() as other:
        AgentContext(db, owner.uid).tasks.get(ident, lock=True)
        other.execute(text("SET LOCAL lock_timeout = '300ms'"))
        assert other.scalar(select(PersonalAgent.id).where(PersonalAgent.id == owner.agent).with_for_update())
        message = AgentContext(other, owner.uid).conversation.append(other.get(PersonalAgent, owner.agent), "user", "a", None)
        task_ops.link(other, message.message_id, ident, "related")
        other.rollback()


def test_an_owner_whose_row_is_held_does_not_hold_up_the_others(world):
    """Dreaming keeps the owner's row for as long as it renders its sources."""
    busy, free = person(world), person(world)
    with world.sessions() as db:
        for owner in (busy, free):
            message = ChatMessage(message_id="q" + owner.agent, chat_id=owner.chat, role="user", content="hi", created_at=utc_now())
            db.add(message)
            db.flush()
            db.add(PersonalMessageInbox(message_id=message.message_id, agent_id=owner.agent, request_key="q", payload={}))
        db.commit()
    waiting = {owner.agent: add_task(world, owner, status="queued", lease=0) for owner in (busy, free)}
    worker = executor_module.Executor()
    with world.sessions() as db:
        db.scalar(select(PersonalAgent).where(PersonalAgent.id == busy.agent).with_for_update())
        started, held = time.monotonic(), []
        turn, _ = scheduler.claim_next("w", held=held)
        asg = worker.claim()
        assert time.monotonic() - started < 2
        with world.sessions() as other:
            assert other.execute(text("SELECT agent_id FROM personal_front_turns WHERE id = :i"), {"i": turn}).scalar() == free.agent
            assert other.get(PersonalAssignment, asg).work_item_id == waiting[free.agent]
        # The loops look again soon: letting go of the row announces nothing.
        assert held == [busy.agent] and worker.contended
        assert worker.claim() is None and worker.contended
    assert worker.claim() is not None and not worker.contended
    assert scheduler.claim_next("w")[0]


def test_housekeeping_statements_on_postgres(world):
    """Their JSON and window conditions compile differently from SQLite, where the rest of the tests run them."""
    from datetime import timedelta

    from personal_agent import health
    from personal_agent.constants import CHANNEL_MARKER
    from personal_agent.conversation import conversations
    from personal_agent.memory import versions
    from personal_agent.memory.models import PersonalMemoryVersion
    from personal_agent.scheduling import heartbeat

    owner, old = person(world), utc_now() - timedelta(days=99)
    decisions = [{"quiet": True}, {"quiet": True, "work_item_ids": []}, {"quiet": True, "work_item_ids": ["t"]}, {"quiet": False}, {}]
    room = "pa_chat_channel_" + owner.uid
    with world.sessions() as db:
        db.add(ChatSession(chat_id=room, user_id=owner.uid, title="IM", extra_data={CHANNEL_MARKER: owner.agent}))
        db.flush()
        for n, decision in enumerate(decisions):
            db.add(ChatMessage(message_id=f"{n}{owner.uid}", chat_id=owner.chat, role="system", content=""))
            db.flush()
            db.add(PersonalMessageInbox(message_id=f"{n}{owner.uid}", agent_id=owner.agent, request_key=str(n), kind="heartbeat",
                                        status="done", payload={}, decision=decision, created_at=old))
        for n in range(3):
            db.add(PersonalMemoryVersion(id=f"v{n}{owner.uid}", agent_id=owner.agent, path="a", writer="user", created_at=old + timedelta(days=n)))
        db.get(PersonalAgent, owner.agent).config = {"channel_sessions_seeded": True}
        db.commit()
        svc = AgentContext(db, owner.uid)
        AgentContext(db, owner.uid, room).conversation.append(svc.identity.agent(), "user", "长" * 200, None)
        db.commit()
        assert heartbeat.cleanup(db) == 2
        assert versions.prune(db) == 2 and versions.prune(db) == 0
        db.commit()
        [listed] = conversations.listing(svc)
        assert listed["preview"] == "长" * 100 and db.get(ChatSession, room).message_count == 1
    entry = health.HealthEntry("loop", owner.uid, 5)
    entry.register()
    entry.stored = 0
    time.sleep(0.01)
    with world.sessions() as db: before = db.get(health.PersonalRuntimeHealth, ("loop", owner.uid)).beat_at
    entry.last_beat = 0
    health._beats.written = 0
    entry.beat()
    with world.sessions() as db: assert db.get(health.PersonalRuntimeHealth, ("loop", owner.uid)).beat_at > before
