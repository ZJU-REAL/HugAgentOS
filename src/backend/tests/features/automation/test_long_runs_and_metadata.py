"""Long scheduled runs leave room for others, and concurrent metadata writers keep each other's keys."""

from datetime import timedelta

import pytest
from core.foundation.db.models import AgentLoop
from core.foundation.infra.time import utc_now
from features.automation.loops import LoopService
from features.automation.models import ScheduledTask, ScheduledTaskRun
from features.automation.service import AutomationService
from orchestration.automations.automation_scheduler import _MAX_STARTING, AutomationScheduler
from sqlalchemy import event
from tests.db_support import file_engine, session_factory, share_factory


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    engine = file_engine(tmp_path / "automation.sqlite")
    factory = session_factory(engine)
    share_factory(monkeypatch, factory)
    yield factory
    engine.dispose()


def _task(db, *, due=False):
    svc = AutomationService(db)
    task = svc.create_task(user_id="u", task_type="prompt", prompt="run", cron_expression="0 9 * * *")
    if due:
        svc.request_manual_trigger(task)
    return task.task_id


def _busy(sessions, started_at):
    with sessions() as db:
        for number in range(_MAX_STARTING):
            db.add(ScheduledTaskRun(run_id=f"r{number}", task_id=_task(db), status="running", started_at=started_at))
        due = _task(db, due=True)
        db.commit()
        return due


def test_long_running_tasks_do_not_stop_a_due_one(sessions):
    due = _busy(sessions, utc_now() - timedelta(hours=1))
    pending = AutomationScheduler._pending()
    assert due in pending and len(pending) == _MAX_STARTING + 1


def test_starts_are_still_limited(sessions):
    due = _busy(sessions, utc_now())
    assert due not in AutomationScheduler._pending()


def test_deleting_a_task_does_not_load_its_history(sessions):
    with sessions() as db:
        task_id = _task(db)
        db.add_all([ScheduledTaskRun(run_id=f"h{n}", task_id=task_id, status="success") for n in range(5)])
        db.commit()
        statements = []
        event.listen(db.get_bind(), "before_cursor_execute", lambda *args: statements.append(args[2]))
        assert AutomationService(db).delete_task(task_id, "u")
        assert not any("SELECT" in s and "result_summary" in s for s in statements)
        assert db.query(ScheduledTask).count() == db.query(ScheduledTaskRun).count() == 0


def test_a_steer_and_the_ledger_written_together_both_survive(sessions):
    with sessions() as db:
        loop_id = LoopService(db).create_loop(
            user_id="u", title="t", goal_spec={}, budget={}, project_id="p").loop_id
    with sessions() as worker, sessions() as user:
        running = LoopService(worker)
        stale = running.get_loop(loop_id)  # the worker's copy predates the instruction
        assert "steering" not in stale.extra_data
        assert LoopService(user).push_steering(loop_id, "first the home page")
        running.save_ledger(loop_id, {"iteration": 2, "requirements": [1]})
        LoopService(user).save_start_params(loop_id, {"model_name": "m", "empty": ""})
        assert running.consume_steering(loop_id) == ["first the home page"]
        assert running.consume_steering(loop_id) == []
    with sessions() as db:
        loop = db.get(AgentLoop, loop_id)
        assert loop.iteration_count == 2
        assert loop.extra_data == {
            "project_id": "p", "steering": [], "ledger": {"iteration": 2, "requirements": [1]},
            "start_params": {"model_name": "m"},
        }
