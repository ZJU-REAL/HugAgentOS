"""What two writers of the same Personal Agent row do to each other, and what a failed or repeated write
leaves behind. The other writer is run at the exact point where its change used to be lost."""

import asyncio
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest
from core.foundation.db.models import ChatMessage, ChatSession
from core.foundation.infra.time import utc_now
from personal_agent import health
from personal_agent.capability_sync import plan, runner
from personal_agent.channels import channel_bridge
from personal_agent.constants import DEFAULTS_VERSION, FILE_MEMORY_KEY
from personal_agent.context import AgentContext
from personal_agent.conversation.router import reply, scheduler
from personal_agent.delivery import delivery
from personal_agent.health import HealthEntry, PersonalRuntimeHealth
from personal_agent.identity import capabilities
from personal_agent.identity.config import update_config
from personal_agent.memory.dreaming import finish
from personal_agent.models import (
    PersonalAgent, PersonalAssignment, PersonalMessageInbox, PersonalSessionOperation, PersonalWorkItem,
)
from personal_agent.scheduling import heartbeat, proactive_state, proactive_tasks, proactive_text
from personal_agent.sessions import session_cloud, session_manager
from personal_agent.tasks import worker as states
from sqlalchemy import event, func, select
from tests.personal_agent_db_support import patch_pa_db
from tests.test_personal_agent import personal_agent_on, sessions, start_run  # noqa: F401
from tests.test_personal_agent_worker import launched, make_world


@pytest.fixture
def world(sessions, monkeypatch):  # noqa: F811
    world = make_world(sessions, monkeypatch)
    patch_pa_db(monkeypatch, sessions, channel_bridge, delivery, reply, scheduler, proactive_state, "personal_agent.tools.email")
    with sessions() as db:
        agent = AgentContext(db, "owner").identity.ensure()
    world.agent, world.chat = agent["id"], agent["chat_id"]
    return world


def running_task(world, **checkpoint):
    with world.sessions() as db:
        ident = AgentContext(db, "owner").tasks.submit("Do it", "k")["id"]
        start_run(db, ident, lease=300)
        row = db.get(PersonalWorkItem, ident)
        row.checkpoint = {**row.checkpoint, **checkpoint}
        db.commit()
    return ident


def task(world, ident):
    with world.sessions() as db:
        return db.get(PersonalWorkItem, ident)


# ── The Worker ──


async def test_an_action_the_user_voided_meanwhile_does_not_run(world, monkeypatch):
    """"Do not send it" arrives while the first of two approved actions runs."""
    ident = running_task(world, approved_actions=["d1", "d2"], approved_action_payloads={
        "d1": {"kind": "hugagent.session"}, "d2": {"kind": "hugagent.session"}})
    ran = []

    async def dispatch(*_args):
        ran.append(1)
        with world.sessions() as db:
            AgentContext(db, "owner").tasks.steer(ident, "先别发", "steer")

    monkeypatch.setattr(session_manager, "dispatch_approved", dispatch)
    await world.module.dispatch_approved(ident, "owner")
    state = task(world, ident).checkpoint
    assert len(ran) == 1 and (state["approved_actions"], state["approved_action_payloads"]) == ([], {})


async def test_a_long_launch_keeps_its_lease_and_is_not_taken_for_a_dead_process(world, monkeypatch):
    with world.sessions() as db:
        ident = AgentContext(db, "owner").tasks.submit("Do it", "k")["id"]
    executor, release = world.executor, asyncio.Event()
    asg = executor.claim()

    async def slow(*_args): await release.wait()

    monkeypatch.setattr(world.module, "dispatch_approved", slow)
    monkeypatch.setattr(world.module, "_LEASE_RENEW_SEC", 0.02)
    executor.busy[asg] = launch = asyncio.create_task(executor.launch(asg))
    with world.sessions() as db:
        for model, key in ((PersonalAssignment, asg), (PersonalWorkItem, ident)):
            db.get(model, key).lease_until = time.time() - 1
        db.commit()
    # Even with the lease run out, this process knows that the launch is its own.
    executor.recover()
    assert task(world, ident).status == "running"
    async with asyncio.timeout(5):
        while task(world, ident).lease_until < time.time() + 60: await asyncio.sleep(0.02)
    # Another process sees a live lease too.
    world.module.Executor().recover()
    assert (task(world, ident).status, task(world, ident).run_id) == ("running", asg)
    release.set()
    await launch
    assert len(world.started) == 1


async def test_a_look_that_finds_nothing_neither_locks_nor_writes(world, monkeypatch):
    _, asg, _ = await launched(world)
    world.executor.observe(asg)
    locked = []
    original = world.executor._look
    monkeypatch.setattr(world.executor, "_look", lambda db, ident, locked: seen(db, ident, locked))

    def seen(db, ident, with_locks):
        locked.append(with_locks)
        return original(db, ident, locked=with_locks)

    assert world.executor.observe(asg).kind == "wait" and locked == [False]


def test_recovery_and_expiry_settle_one_task_per_transaction(world):
    """Each writes to its owner's conversation: a transaction with two of them could deadlock."""
    with world.sessions() as db:
        for n in range(2):
            ident = f"beat{n}"
            db.add(PersonalWorkItem(id=ident, agent_id=world.agent, request_key=f"heartbeat:{n}", goal="g", status="waiting",
                checkpoint={"source_chat_id": world.chat, "pending_approval": {"id": "a", "at": 1, "action": {"kind": "email.send"}}}))
            db.add(PersonalWorkItem(id=f"old{n}", agent_id=world.agent, request_key=f"k{n}", goal="g", status="running",
                run_id="r", lease_until=1, checkpoint={"source_chat_id": world.chat, "auto_resumes": 9}))
        db.commit()
    commits = []
    engine = world.sessions.kw["bind"]
    event.listen(engine, "commit", commits.append)
    with world.sessions() as db:
        assert proactive_tasks.expire(db) == 2
    assert {task(world, f"beat{n}").status for n in range(2)} == {"cancelled"} and len(commits) >= 2
    commits.clear()
    world.executor.recover()
    assert {task(world, f"old{n}").status for n in range(2)} == {"waiting"} and len(commits) >= 2


def test_a_notice_that_cannot_be_written_leaves_the_settlement_usable(world, monkeypatch):
    ident = running_task(world)

    def broken(self, *_a, **_k):
        self.db.add(PersonalMessageInbox(message_id="nowhere", agent_id=None, request_key="k", payload={}))
        self.db.flush()

    monkeypatch.setattr("personal_agent.conversation.service.ConversationService.append", broken)
    with world.sessions() as db:
        states.pause(db, db.get(PersonalWorkItem, ident), "wait")
        db.commit()
    assert task(world, ident).status == "waiting"


# ── The conversation ──


def test_two_writers_count_both_messages(world):
    with world.sessions() as db:
        held = db.get(ChatSession, world.chat)
        before = held.message_count
        svc = AgentContext(db, "owner")
        # Read into the session, then changed by another transaction before this one writes.
        with world.sessions() as other:
            AgentContext(other, "owner").conversation.append(other.get(PersonalAgent, world.agent), "user", "a", None)
            other.commit()
        for text in ("b", "c"): svc.conversation.append(svc.identity.agent(), "user", text, None)
        db.commit()
        assert held in db
    with world.sessions() as db:
        assert db.get(ChatSession, world.chat).message_count == before + 3


def test_a_reply_that_could_not_be_stored_is_written_by_the_settlement(world, monkeypatch):
    turn = SimpleNamespace(id="turn", owner="w", chat_id=world.chat, head="pa_msg_1", only=None,
                           triggers=[SimpleNamespace(seq=0, payload={}, type=SimpleNamespace(from_user=False))])
    stream = reply.ReplyStream(turn)
    stream.take("text_delta", "The answer")
    monkeypatch.setattr("personal_agent.conversation.router.turn.owned", lambda *_a, **_k: SimpleNamespace(reply_ids=[]))
    with monkeypatch.context() as patch:
        def lost(_self): raise ConnectionError("server closed the connection")
        patch.setattr("sqlalchemy.orm.Session.commit", lost)
        with pytest.raises(ConnectionError): stream.flush()
    with world.sessions() as db:
        assert stream.final(db).content == "The answer"
        db.commit()


def test_an_im_delivery_that_ends_while_dreaming_acknowledges_stays_sent(world):
    def message(ident):
        return ChatMessage(message_id=ident, chat_id=world.chat, role="assistant", content="1", extra_data={
            FILE_MEMORY_KEY: {"agent_id": world.agent, "status": "written"},
            "channel_delivery": {"origin": {"channel_id": "ch"}, "status": "pending", "attempts": 1, "file_ids": []}})
    with world.sessions() as db:
        db.add(message("m"))
        db.commit()
    with world.sessions() as db:
        held = db.get(ChatMessage, "m")  # collected earlier in this session
        _, _, claimed = channel_bridge.claim_delivery("m")
        channel_bridge.record_delivery("m", claimed["token"], status="sent")
        finish._acknowledge(db, SimpleNamespace(receipts=["m"], genesis=False), [])
        db.commit()
        assert held in db
    with world.sessions() as db:
        extra = db.get(ChatMessage, "m").extra_data
        assert extra["channel_delivery"]["status"] == "sent" and extra[FILE_MEMORY_KEY]["dreamed"] is True


async def test_an_im_message_that_lost_a_deadlock_is_admitted_on_the_second_try(monkeypatch):
    from sqlalchemy.exc import OperationalError

    calls = []

    def admit(state):
        def write(_db, text):
            calls.append(text)
            if len(calls) == 1: raise OperationalError("UPDATE", {}, type("Lost", (Exception,), {"sqlstate": state})())
            return text
        return write

    assert await channel_bridge._store(admit("40P01"), "同意") == "同意" and len(calls) == 2
    calls.clear()
    with pytest.raises(OperationalError): await channel_bridge._store(admit("57P01"), "同意")
    assert len(calls) == 1


# ── The agent's config ──


def test_the_first_summary_note_is_part_of_the_settlements_own_transaction(world, monkeypatch):
    """On SQLite a second session would wait for the write lock this one holds until it gives up."""
    monkeypatch.setattr(proactive_text, "read_checklist", lambda _ident: "")
    monkeypatch.setattr(proactive_text, "_introduced", set())
    with world.sessions() as db:
        db.add(ChatMessage(message_id="s", chat_id=world.chat, role="assistant", content="s"))
        db.flush()
        started = time.monotonic()
        assert proactive_text.first_summary_note(db, world.agent) and time.monotonic() - started < 1
        db.rollback()
    # Not spent by the settlement that failed; given once by the one that succeeds.
    for expected in (True, False, False):
        with world.sessions() as db:
            assert bool(proactive_text.first_summary_note(db, world.agent)) is expected
            db.commit()


def test_an_upgrade_of_the_defaults_keeps_what_another_writer_added(world, monkeypatch):
    with world.sessions() as db:
        row = db.get(PersonalAgent, world.agent)
        config = {key: value for key, value in row.config.items() if key != "capability_selection"}
        row.config = {**config, "defaults_version": 1}
        db.commit()
    original = capabilities.default_capabilities

    def meanwhile(db, uid):
        found = original(db, uid)
        with world.sessions() as other:
            update_config(other, "owner", lambda config: config.update(timezone="Asia/Tokyo"))
        return found

    monkeypatch.setattr(capabilities, "default_capabilities", meanwhile)
    with world.sessions() as db:
        AgentContext(db, "owner").identity.ensure()
    with world.sessions() as db:
        config = db.get(PersonalAgent, world.agent).config
    assert (config["timezone"], config["defaults_version"]) == ("Asia/Tokyo", DEFAULTS_VERSION) and "capability_selection" in config


def test_a_capability_sync_that_changes_nothing_writes_nothing(world, monkeypatch, tmp_path):
    outcome = {"status": "ok", "error": None, "skipped": [], "changed": False}
    monkeypatch.setattr(runner, "apply", lambda *_: dict(outcome))
    monkeypatch.setattr(plan, "build", lambda *_: None)

    def sync():
        with world.sessions() as db:
            runner.sync(db, "owner")
            return db.get(PersonalAgent, world.agent).config["capability_sync"]

    first = sync()
    assert sync() == first
    outcome["changed"] = True
    assert sync()["synced_at"] > first["synced_at"]


# ── Files, reads, housekeeping ──


def test_a_file_is_uploaded_before_anything_is_locked(world, monkeypatch):
    ident = running_task(world)
    with world.sessions() as db:
        row = db.get(PersonalWorkItem, ident)
        state = {"run_id": row.run_id, "owner": row.owner, "generation": 1}
    open_transactions, steered = [], []
    engine = world.sessions.kw["bind"]
    event.listen(engine, "begin", lambda conn: open_transactions.append(conn))
    for name in ("commit", "rollback"): event.listen(engine, name, lambda conn: open_transactions.clear())

    def upload(_content, key):
        assert open_transactions == []
        # The user can still reach the task.
        with world.sessions() as db: AgentContext(db, "owner").tasks.steer(ident, "继续", "steer")
        steered.append(key)
        return "url"

    kept = SimpleNamespace(upload_bytes=upload, delete=lambda key: steered.remove(key))
    monkeypatch.setattr("core.workspace.files.storage.get_storage", lambda: kept)
    send = lambda: delivery._publish(ident, "owner", state, "pa_delivery_1", "pa_file_1", "hash", b"x", "a.txt", "text/plain", "")
    assert send()["delivered"] and len(steered) == 1
    kept.upload_bytes = lambda _content, key: steered.append(key) or "url"
    # A repeated delivery answers with the first receipt and leaves no second object behind.
    assert send()["artifact_id"] == "pa_file_1" and len(steered) == 1


async def test_a_web_read_is_answered_without_a_queue_row(world, monkeypatch):
    ident = running_task(world)

    async def execute(user, operation, args, origin=None): return {"operation": operation}

    monkeypatch.setattr(session_cloud, "execute", execute)
    row = task(world, ident)
    user, grant = SimpleNamespace(user_id="owner"), {"task": ident, "run": row.run_id, "owner": row.owner}
    job = await session_manager.dispatch(user, "web", "chat.list", {}, "key", grant, wait=True)
    assert (job["status"], job["result"]) == ("completed", {"operation": "chat.list"}) and job["id"]
    with world.sessions() as db:
        assert db.scalar(select(func.count()).select_from(PersonalSessionOperation)) == 0
    with pytest.raises(ValueError):
        await session_manager.dispatch(user, "web", "chat.list", {}, "key", {**grant, "run": "another"})


def test_checks_that_stay_never_stop_the_cleanup_of_quiet_ones(world):
    """More kept checks than one batch holds, all older than the quiet one."""
    old = utc_now() - timedelta(days=9)
    kept = [{"quiet": False}, {"quiet": True, "work_item_ids": ["t"]}, {}]
    with world.sessions() as db:
        for n in range(520):
            quiet = n >= 510
            decision = [{"quiet": True}, {"quiet": True, "work_item_ids": []}][n % 2] if quiet else kept[n % 3]
            db.add(ChatMessage(message_id=f"h{n}", chat_id=world.chat, chat_seq=1000 + n, role="system", content=""))
            db.add(PersonalMessageInbox(message_id=f"h{n}", agent_id=world.agent, request_key=f"h{n}", kind="heartbeat",
                status="done", payload={}, decision=decision, created_at=old + timedelta(seconds=n)))
        db.commit()
        assert heartbeat.cleanup(db) == 10 and heartbeat.cleanup(db) == 0
        assert db.scalar(select(func.count()).select_from(PersonalMessageInbox)) == 510
        assert db.get(ChatMessage, "h519") is None and db.get(ChatMessage, "h0") is not None


def test_the_beats_of_one_process_are_stored_together(world, monkeypatch):
    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(health.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(health, "_beats", health._Beats())
    start = utc_now()
    monkeypatch.setattr(health, "utc_now", lambda: start + timedelta(seconds=clock.now - 1000))
    entries = [HealthEntry(f"loop{n}", "p", 3 if n else 60) for n in range(10)]
    for entry in entries: entry.register()
    commits = []
    event.listen(world.sessions.kw["bind"], "commit", commits.append)
    stopped = entries[-1]
    for _ in range(60):
        clock.now += 1
        for entry in entries:
            if entry is not stopped: entry.beat()
    assert len(commits) <= 60 / health.MIN_BEAT_SEC + 1
    with world.sessions() as db:
        rows = {row["name"]: row for row in health.board(db)}
        # A loop that stopped still reads as stale; the others, slow or fast, do not.
        assert [name for name, row in rows.items() if row["stale"]] == [stopped.name]
        assert db.scalar(select(func.count()).select_from(PersonalRuntimeHealth)) == 10
