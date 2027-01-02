"""Task numbers: RW-YYYYMMDD-NNNN per run, RW-…-NN per sub-agent call, backfilled on upgrade."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import core.foundation.observability.log_records as log_records
from core.foundation.harness import constants as harness_constants
import pytest
from core.foundation.db.models import ChatRun, ChatSession, SubAgentCallLog, TaskNumberCounter
from tests.db_support import file_engine, session_factory

NOON = datetime(2026, 10, 8, 4, 0, tzinfo=timezone.utc)


def _day(at: datetime) -> str:
    return f"{at.astimezone():%Y%m%d}"


@pytest.fixture()
def factory(tmp_path, monkeypatch):
    engine = file_engine(tmp_path / 'task-numbers.sqlite')
    sessions = session_factory(engine)
    with sessions() as db:
        db.add(ChatSession(chat_id="chat-1", user_id="u1", title="t"))
        db.commit()
    monkeypatch.setattr(log_records, "SessionLocal", sessions)
    monkeypatch.setattr(harness_constants, "SUBAGENT_LOG_ENABLED", True)
    yield sessions
    engine.dispose()


def _add_run(sessions, run_id: str, at: datetime = NOON) -> str:
    with sessions() as db:
        run = ChatRun(run_id=run_id, chat_id="chat-1", user_id="u1", message_id=f"msg-{run_id}", created_at=at)
        db.add(run)
        db.commit()
        return run.task_no


def _sub(sessions, log_id: str, run_id: str, *, kind: str = "user_agent", parent: str | None = None) -> str:
    log_records.write_subagent_create_sync({
        "id": log_id, "run_id": run_id, "subagent_name": log_id, "subagent_type": kind,
        "parent_subagent_log_id": parent, "message_id": f"msg-{run_id}",
    })
    with sessions() as db:
        return db.get(SubAgentCallLog, log_id).task_no


def test_concurrent_admissions_never_share_a_number(factory):
    with ThreadPoolExecutor(max_workers=8) as pool:
        numbers = list(pool.map(lambda i: _add_run(factory, f"c{i}"), range(24)))
    assert sorted(numbers) == [f"RW-{_day(NOON)}-{n:04d}" for n in range(1, 25)]
    with factory() as db:
        assert db.get(TaskNumberCounter, _day(NOON)).last_seq == 24


def test_subtasks_are_numbered_under_whoever_dispatched_them(factory):
    main = _add_run(factory, "r1")
    assert _sub(factory, "a", "r1") == f"{main}-01"
    assert _sub(factory, "b", "r1") == f"{main}-02"
    assert _sub(factory, "a1", "r1", parent="a") == f"{main}-01-01"  # called by sub-agent a
    assert _sub(factory, "c", "r1") == f"{main}-03"


def test_plan_steps_number_under_the_run_and_the_coordinator_keeps_its_number(factory):
    main = _add_run(factory, "r1")
    assert _sub(factory, "plan", "r1", kind="plan_mode") == main
    assert _sub(factory, "s1", "r1", kind="plan_step", parent="plan") == f"{main}-01"
    assert _sub(factory, "s2", "r1", kind="plan_step", parent="plan") == f"{main}-02"


# ── Upgrade backfill ───────────────────────────────────────────────────────
