"""What a finished or dead run still holds is given back, and a live one is left alone."""

import asyncio
from datetime import timedelta

import core.runs.ownership as ownership
import core.runs.tasks as tasks
import core.runs.watchdog as watchdog
import orchestration.loops.recovery as loop_recovery
import pytest
from core.foundation.db.models import AgentLoop, ChatRun, ChatSession
from core.foundation.infra.time import utc_now
from core.runs import constants as run_constants
from core.runs.journal.run_journal import RunJournal
from tests.db_support import file_engine, session_factory, share_factory

_LONG_AGO = utc_now() - timedelta(minutes=10)


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    engine = file_engine(tmp_path / "runs.sqlite")
    factory = session_factory(engine)
    share_factory(monkeypatch, factory)

    async def silent(*args, **kwargs):
        return None

    monkeypatch.setattr(watchdog.writer, "write_terminal_to_stream", silent)
    yield factory
    engine.dispose()


def _run(sessions, run_id, **fields):
    values = {"status": "cancelled", "updated_at": _LONG_AGO, "created_at": _LONG_AGO, "started_at": _LONG_AGO,
              "request_payload": {"kind": "chat"}, **fields}
    with sessions() as db:
        if db.get(ChatSession, f"c-{run_id}") is None:
            db.add(ChatSession(chat_id=f"c-{run_id}", user_id="u", title="t"))
            db.flush()
        db.add(ChatRun(run_id=run_id, chat_id=f"c-{run_id}", user_id="u", message_id=f"m-{run_id}", **values))
        db.commit()


def _get(sessions, run_id):
    with sessions() as db:
        return db.get(ChatRun, run_id)


async def test_only_slots_nobody_will_give_back_are_released(sessions):
    _run(sessions, "dead", writer_slot="main")
    _run(sessions, "attention", writer_slot="main", status="needs_attention")
    _run(sessions, "stopping", writer_slot="main", updated_at=utc_now())
    _run(sessions, "local", writer_slot="main")
    _run(sessions, "running", writer_slot="main", status="running")
    worker = asyncio.create_task(asyncio.sleep(30))
    tasks.process_state().active_runs["local"] = worker
    try:
        assert ownership.release_abandoned_writers() == 2
        assert ownership.release_abandoned_writers() == 0
    finally:
        tasks.process_state().active_runs.pop("local")
        worker.cancel()
    held = {run_id: _get(sessions, run_id).writer_slot for run_id in ("dead", "attention", "stopping", "local", "running")}
    assert held == {"dead": None, "attention": None, "stopping": "main", "local": "main", "running": "main"}
    assert _get(sessions, "dead").updated_at == _LONG_AGO  # housekeeping is not activity


def test_a_run_accepted_a_moment_ago_is_not_taken_for_an_orphan(sessions):
    journal = RunJournal(sessions)
    now = utc_now()
    _run(sessions, "new-chat", status="pending", writer_slot="main", created_at=now, started_at=None)
    _run(sessions, "new-item", status="pending", created_at=now, started_at=None, recovery_snapshot={"kind": "batch_item"})
    _run(sessions, "old-chat", status="pending", writer_slot="main", started_at=None)
    assert {(d.run_id, d.action) for d in journal.recover()} == {("old-chat", "failed")}
    assert _get(sessions, "new-chat").status == _get(sessions, "new-item").status == "pending"


@pytest.mark.parametrize("kind", ["plan_execute", "autonomous_loop", "personal_agent_turn"])
async def test_a_run_whose_worker_died_is_settled_without_the_half_hour_wait(sessions, kind):
    began = utc_now() - timedelta(minutes=5)
    lost, fresh = utc_now() - timedelta(seconds=run_constants.RUN_LEASE_SECONDS + 5), utc_now() + timedelta(seconds=60)
    common = {"status": "running", "request_payload": {"kind": kind}, "started_at": began, "lease_owner": "w"}
    _run(sessions, "lost", lease_expires_at=lost, **common)
    _run(sessions, "alive", lease_expires_at=fresh, **common)
    assert await watchdog.reap_stale_runs() == 1
    assert (_get(sessions, "lost").status, _get(sessions, "alive").status) == ("failed", "running")


async def test_loops_running_elsewhere_are_not_marked_interrupted(sessions, monkeypatch):
    monkeypatch.delenv("LOOP_AUTO_RESUME", raising=False)
    later = []
    monkeypatch.setattr(loop_recovery, "spawn", lambda coro, name: (coro.close(), later.append(name)))
    _run(sessions, "live", status="running", lease_expires_at=utc_now() + timedelta(seconds=60))
    _run(sessions, "gone", status="running", lease_expires_at=_LONG_AGO)
    with sessions() as db:
        for name in ("live", "gone"):
            db.add(AgentLoop(loop_id=name, user_id="u", chat_id=f"c-{name}", title="t", goal_spec={}, budget={}, status="running"))
        db.commit()
    await loop_recovery.resume_running_loops()
    with sessions() as db:
        assert {x.loop_id: x.status for x in db.query(AgentLoop)} == {"live": "running", "gone": "interrupted"}
    # The lease of a process that has just died is still valid: looked at again once it ran out.
    assert later == ["loop_recovery_recheck"]
