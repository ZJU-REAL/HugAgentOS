"""The background loops of Personal Agent read in batches and write only what changed: their cost must
not grow with the owners, runs and devices that have nothing to do."""

import asyncio
import time
from types import SimpleNamespace

import pytest
from core.foundation.db.models import ChatMessage, ChatSession, UserShadow
from personal_agent.constants import DREAMING_KEY, FILE_MEMORY_KEY, SESSION_TOOL_KEY_PREFIX
from personal_agent.models import (
    PersonalAgent,
    PersonalDevice,
    PersonalDeviceCommand,
    PersonalFrontTurn,
    PersonalMessageInbox,
    PersonalSessionOperation,
    PersonalWorkItem,
)
from sqlalchemy import event, select, update
from tests.db_support import memory_engine, session_factory
from tests.personal_agent_db_support import patch_pa_db

OWNERS = 6


@pytest.fixture
def world(monkeypatch):
    from personal_agent.conversation.router import scheduler
    from personal_agent.sessions import session_watch

    engine = memory_engine()
    factory = session_factory(engine)
    patch_pa_db(monkeypatch, factory, scheduler, session_watch)
    monkeypatch.setattr("personal_agent.access.allowed", lambda db, uid: True)
    with factory() as db:
        for n in range(OWNERS):
            db.add_all(
                [
                    UserShadow(user_id=f"u{n}", user_center_id=f"u{n}", username=f"u{n}"),
                    ChatSession(chat_id=f"pa_chat_{n}", user_id=f"u{n}", title="Hugo"),
                ]
            )
        db.flush()
        for n in range(OWNERS):
            db.add(
                PersonalAgent(
                    id=f"pa_{n}",
                    user_id=f"u{n}",
                    chat_id=f"pa_chat_{n}",
                    sandbox_session_id=f"pa_box_{n}",
                    config={},
                )
            )
        db.commit()
    statements = []
    event.listen(engine, "before_cursor_execute", lambda c, cur, sql, *a: statements.append(sql))
    yield SimpleNamespace(factory=factory, statements=statements)
    engine.dispose()


def message(db, n, ident, **values):
    row = ChatMessage(message_id=ident, chat_id=f"pa_chat_{n}", role="user", content="hi", **values)
    db.add(row)
    db.flush()
    return row


def pending(db, n, ident):
    message(db, n, ident)
    db.add(
        PersonalMessageInbox(
            message_id=ident,
            agent_id=f"pa_{n}",
            request_key=ident,
            chat_id=f"pa_chat_{n}",
            payload={},
        )
    )


def turn(n, lease):
    return PersonalFrontTurn(
        id=f"t{n}", agent_id=f"pa_{n}", chat_id=f"pa_chat_{n}", owner="w", lease_until=lease
    )


def test_a_claim_does_not_touch_owners_whose_turn_is_live(world):
    from personal_agent.conversation.router import scheduler

    with world.factory() as db:
        for n in range(OWNERS):
            pending(db, n, f"m{n}")
            db.add(turn(n, time.time() + 60))
        db.commit()
    world.statements.clear()
    assert scheduler.claim("w2") is None and len(world.statements) == 1
    # The oldest owner without a live turn is served; one whose lease ran out is taken over.
    with world.factory() as db:
        db.get(PersonalFrontTurn, "t3").status = "done"
        db.get(PersonalFrontTurn, "t5").lease_until = time.time() - 1
        db.commit()
    first, second = scheduler.claim("w2"), scheduler.claim("w2")
    with world.factory() as db:
        assert db.get(PersonalFrontTurn, first).agent_id == "pa_3"
    assert second == "t5" and scheduler.claim("w2") is None


def test_the_session_watch_sorts_out_reported_runs_in_one_go(world):
    from datetime import timedelta

    from core.foundation.infra.time import utc_now
    from personal_agent.sessions.session_watch import unreported

    with world.factory() as db:
        for n in range(OWNERS):
            db.add(
                PersonalWorkItem(
                    id=f"task{n}",
                    agent_id=f"pa_{n}",
                    request_key="k",
                    goal="g",
                    checkpoint={"observed_runs": ["r2"]},
                    status="running" if n == 1 else "completed",
                )
            )
            db.flush()
            db.add(
                PersonalSessionOperation(
                    id=f"op{n}",
                    user_id=f"u{n}",
                    target="cloud",
                    request_key=SESSION_TOOL_KEY_PREFIX + str(n),
                    operation="chat.send",
                    args={},
                    work_item_id=f"task{n}",
                    status="completed",
                    result={"run_id": f"r{n}"},
                    deadline=0,
                )
            )
        for n in (0, 4):
            message(db, n, f"ev{n}")
            db.add(
                PersonalMessageInbox(
                    message_id=f"ev{n}", agent_id=f"pa_{n}", request_key=f"run:r{n}", payload={}
                )
            )
        # Another agent's report of the same key does not count.
        message(db, 0, "other")
        db.add(
            PersonalMessageInbox(
                message_id="other", agent_id="pa_0", request_key="run:r5", payload={}
            )
        )
        db.commit()
        world.statements.clear()
        # 0 and 4 were reported, 1 still works, 2 saw its run end itself.
        assert [run for _, run, _, _ in unreported(db, utc_now() - timedelta(hours=1))] == [
            "r3",
            "r5",
        ]
        assert (
            len(world.statements) == 3 + 3
        )  # three batches, then the rows of the three candidates


def test_the_dreaming_plan_reads_all_runs_at_once(world):
    from personal_agent.memory.dreaming import runs

    now = time.time()
    with world.factory() as db:
        for n in range(OWNERS):
            state = {"run_id": f"run{n}", "slot": now + 9e5} if n else {"slot": now + 9e5}
            db.get(PersonalAgent, f"pa_{n}").config = {"dreaming_state": state}
            # Agent 5 names a run that is gone.
            if 0 < n < 5:
                message(
                    db,
                    n,
                    f"run{n}",
                    extra_data={
                        DREAMING_KEY: {
                            "status": "retry" if n == 2 else "done",
                            "next_retry": now + 30,
                        }
                    },
                )
        db.commit()
    world.statements.clear()
    due, later = runs.plan(world.factory, now)
    assert due == [] and later == now + 30 and len(world.statements) == 2


def test_journal_scans_stay_in_the_agents_own_conversations(world):
    from core.foundation.infra.time import utc_now
    from personal_agent.constants import CHANNEL_MARKER
    from personal_agent.memory.dreaming import runs

    receipt = {FILE_MEMORY_KEY: {"agent_id": "pa_1", "status": "written"}}
    with world.factory() as db:
        db.add(
            ChatSession(
                chat_id="pa_chat_channel_x",
                user_id="u1",
                title="IM",
                deleted_at=utc_now(),
                extra_data={CHANNEL_MARKER: "pa_1"},
            )
        )
        db.flush()
        message(db, 1, "main", extra_data=receipt)
        db.add(
            ChatMessage(
                message_id="im",
                chat_id="pa_chat_channel_x",
                role="user",
                content="hi",
                extra_data=receipt,
            )
        )
        db.commit()
        # The IM conversation counts, also once it is deleted: collect.prepare marks its receipts skipped.
        assert {
            row.message_id for row in db.scalars(runs.pending_query(db.get(PersonalAgent, "pa_1")))
        } == {"main", "im"}


def test_an_idle_device_claim_writes_nothing_while_its_report_is_fresh(world):
    import hashlib

    from personal_agent.computer import devices

    now = time.time()
    with world.factory() as db:
        db.add(
            PersonalWorkItem(
                id="task",
                agent_id="pa_1",
                request_key="k",
                goal="g",
                status="running",
                run_id="r",
                lease_until=now + 60,
                checkpoint={},
            )
        )
        db.add(
            PersonalDevice(
                id="dev",
                user_id="u1",
                name="Mac",
                platform="macos",
                secret_hash=hashlib.sha256(b"tok").hexdigest(),
                capabilities=[],
                last_seen=now - 1,
                control_enabled=1,
                sessions_enabled=1,
            )
        )
        db.commit()

    def claim():
        world.statements.clear()
        with world.factory() as db:
            return devices.claim(db, "dev", "tok", {"command", "session"})

    assert claim() == {"command": None, "operation": None}
    assert (
        not any(sql.startswith("UPDATE") for sql in world.statements) and len(world.statements) == 2
    )
    # A stale report is refreshed, and a queued command is handed out at once.
    with world.factory() as db:
        db.get(PersonalDevice, "dev").last_seen = now - 10
        db.commit()
    claim()
    with world.factory() as db:
        assert db.get(PersonalDevice, "dev").last_seen >= now
        db.add(
            PersonalDeviceCommand(
                id="c",
                device_id="dev",
                epoch=1,
                work_item_id="task",
                run_id="r",
                action={"type": "read"},
                deadline=now + 60,
            )
        )
        db.commit()
    assert claim()["command"]["id"] == "c" and claim()["command"] is None
    with pytest.raises(LookupError):
        with world.factory() as db:
            devices.claim(db, "dev", "wrong", {"command"})


def test_repeated_updates_of_one_message_look_its_conversation_up_once(world, monkeypatch):
    from personal_agent.conversation import live

    sent = []
    monkeypatch.setattr(live, "_publisher", lambda: SimpleNamespace(submit=sent.append))
    monkeypatch.setattr(live, "_MESSAGE_CHATS", {})
    with world.factory() as db:
        db.add(ChatSession(chat_id="plain", user_id="u1", title="chat"))
        db.flush()
        db.add(ChatMessage(message_id="reply", chat_id="plain", role="assistant", content=""))
        message(db, 1, "mine")
        db.commit()
        sent.clear()
        world.statements.clear()
        for text in "abc":
            db.execute(
                update(ChatMessage).where(ChatMessage.message_id == "reply").values(content=text)
            )
            db.commit()
        assert sum(sql.startswith("SELECT") for sql in world.statements) == 1 and sent == []
        for text in "ab":
            db.execute(
                update(ChatMessage).where(ChatMessage.message_id == "mine").values(content=text)
            )
            db.commit()
        assert sent == [{("u1", "pa_chat_1")}] * 2
        # Any other condition is still looked up as it is.
        db.execute(
            update(ChatMessage)
            .where(ChatMessage.message_id == "mine", ChatMessage.role == "system")
            .values(content="x")
        )
        db.commit()
        assert (
            len(sent) == 2
            and db.scalar(select(ChatMessage.content).where(ChatMessage.message_id == "mine"))
            == "b"
        )


def test_connected_computers_are_checked_side_by_side(monkeypatch):
    from personal_agent import background
    from personal_agent.computer import sandbox

    rows = [(f"pa_{n}", f"box{n}", f"u{n}") for n in range(12)]
    marked, running, most, cold = [], set(), [], []

    async def in_session(fn):
        if fn.__name__ == "_computer_bindings":
            return rows
        fn(SimpleNamespace(get=lambda model, ident: marked.append(ident), commit=lambda: None))

    class Provider:
        async def ensure_user_workspace(self, box, uid):
            running.add(box)
            (most if box != "box11" else cold).append(len(running))
            await asyncio.sleep(0.01)
            running.discard(box)
            if box == "box3":
                raise RuntimeError("down")

        async def touch_session(self, box):
            pass

    monkeypatch.setattr(background, "run_in_session", in_session)
    monkeypatch.setattr(sandbox, "get_personal_sandbox_provider", Provider)
    # Computer 11 is not connected yet: it may have to be created, so it goes alone.
    monkeypatch.setattr(sandbox, "cached_computer_ids", lambda: {box for _, box, _ in rows[:11]})

    async def nothing(*args):
        return 0

    monkeypatch.setattr(sandbox, "forget_unbound_computers", nothing)
    asyncio.run(background.BackgroundServices("o").maintain_computers())
    assert max(most) == background._COMPUTER_CHECKS and cold == [1] and marked == ["pa_3"]
