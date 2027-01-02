"""Task lifecycle: durable acceptance, one-shot completion, re-enabling and deletion."""
import pytest
from datetime import timedelta
from sqlalchemy import event
from core.foundation.db.models import ChatSession
from core.foundation.infra.time import utc_now
from features.automation.admission import admit
from features.automation.models import ScheduledTaskRun
from features.automation.service import AutomationService


def _task(db, **kw):
    svc = AutomationService(db)
    return svc, svc.create_task(user_id="u1", task_type="prompt", prompt="run",
                               cron_expression="30 10 29 6 *", **kw)


def test_manual_acceptance_is_durable_and_does_not_move_schedule(db_session):
    svc, task = _task(db_session)
    before = task.next_run_at
    svc.request_manual_trigger(task)
    svc.request_manual_trigger(task)
    ids = admit(db_session, 8)
    assert len(ids) == 1
    run = db_session.get(ScheduledTaskRun, ids[0])
    assert run.status == "pending"
    assert task.manual_trigger_at is None
    assert task.run_count == 1
    assert task.next_run_at == before
    assert admit(db_session, 8) == []


def test_busy_task_retains_manual_trigger_for_after_completion(db_session):
    svc, task = _task(db_session)
    svc.request_manual_trigger(task)
    run_id = admit(db_session, 8)[0]
    svc.request_manual_trigger(task)
    assert admit(db_session, 8) == []
    assert task.manual_trigger_at is not None
    db_session.get(ScheduledTaskRun, run_id).status = "success"
    db_session.commit()
    assert len(admit(db_session, 8)) == 1
    assert task.run_count == 2


def test_paused_task_manual_trigger_is_accepted(db_session):
    svc, task = _task(db_session)
    svc.pause_task(task.task_id, "u1")
    svc.request_manual_trigger(task)
    assert len(admit(db_session, 8)) == 1


@pytest.mark.parametrize("manual", [True, False])
def test_failed_acceptance_does_not_consume_trigger(db_session, manual):
    svc, task = _task(db_session, schedule_type="once")
    task.next_run_at = utc_now() - timedelta(seconds=5)
    if manual:
        svc.request_manual_trigger(task)
    db_session.commit()
    before = task.next_run_at
    def fail(*args):
        raise RuntimeError("storage failed")
    event.listen(db_session, "before_commit", fail)
    try:
        with pytest.raises(RuntimeError):
            admit(db_session, 8)
    finally:
        event.remove(db_session, "before_commit", fail)
        db_session.rollback()
    db_session.refresh(task)
    assert task.run_count == 0
    assert task.next_run_at == before
    assert bool(task.manual_trigger_at) == manual
    assert db_session.query(ScheduledTaskRun).count() == 0


def test_admission_is_bounded(db_session):
    for _ in range(4):
        svc, task = _task(db_session)
        svc.request_manual_trigger(task)
    assert len(admit(db_session, 2)) == 2
    assert len(admit(db_session, 2)) == 2


def _accept(db, *, schedule_type="once", max_runs=None):
    svc, task = _task(db, schedule_type=schedule_type, max_runs=max_runs)
    task.next_run_at = utc_now() - timedelta(seconds=5)
    db.commit()
    run_id = admit(db, 1)[0]
    return svc, task, db.get(ScheduledTaskRun, run_id)


def test_oneshot_is_pending_after_schedule_is_consumed(db_session):
    svc, task, run = _accept(db_session)
    assert task.status == "active"
    assert task.next_run_at is None
    assert task.run_count == 1
    assert run.status == "pending"
    assert admit(db_session, 1) == []
    run.status = "success"
    db_session.commit()
    svc.finalize_after_run(task.task_id)
    assert task.status == "completed"


def test_recurring_continues_after_completed_invocation(db_session):
    svc, task, run = _accept(db_session, schedule_type="recurring")
    assert task.next_run_at > utc_now()
    run.status = "success"
    db_session.commit()
    svc.finalize_after_run(task.task_id)
    assert task.status == "active"


def test_max_runs_and_disabled_are_respected(db_session):
    svc, task, run = _accept(db_session, schedule_type="recurring", max_runs=1)
    assert task.next_run_at is None
    svc.update_task_system(task.task_id, status="disabled")
    run.status = "failed"
    db_session.commit()
    svc.finalize_after_run(task.task_id)
    assert task.status == "disabled"


def _disabled_task(db, **kw):
    svc, task = _task(db, **kw)
    svc.update_task_system(task.task_id, status="disabled", consecutive_failures=3,
                           last_error="boom")
    return svc, task


def test_reenable_resets_failures_and_reschedules(db_session):
    svc, task = _disabled_task(db_session)
    resumed = svc.resume_task(task.task_id, "u1")
    assert resumed.status == "active"
    assert resumed.consecutive_failures == 0
    assert resumed.last_error is None
    assert resumed.next_run_at > utc_now()


def test_reenable_manual_task_stays_unscheduled(db_session):
    svc, task = _disabled_task(db_session, schedule_type="manual")
    resumed = svc.resume_task(task.task_id, "u1")
    assert resumed.status == "active"
    assert resumed.next_run_at is None


def test_reenable_is_owner_only_and_not_for_finished_tasks(db_session):
    svc, task = _disabled_task(db_session)
    assert svc.resume_task(task.task_id, "someone-else") is None
    svc.update_task_system(task.task_id, status="completed")
    assert svc.resume_task(task.task_id, "u1") is None


def test_pause_resume_keeps_failure_count(db_session):
    svc, task = _task(db_session)
    svc.update_task_system(task.task_id, consecutive_failures=2, last_error="boom")
    svc.pause_task(task.task_id, "u1")
    resumed = svc.resume_task(task.task_id, "u1")
    assert resumed.consecutive_failures == 2
    assert resumed.last_error == "boom"


def test_delete_task_soft_deletes_its_run_and_setup_chats_only(db_session):
    svc, task = _task(db_session)
    _, other = _task(db_session)
    db_session.add_all([
        ChatSession(chat_id="chat_run", user_id="u1",
                    extra_data={"automation_task_id": task.task_id, "automation_run": True}),
        ChatSession(chat_id="chat_setup", user_id="u1",
                    extra_data={"automation_task_id": task.task_id}),
        ChatSession(chat_id="chat_other_task", user_id="u1",
                    extra_data={"automation_task_id": other.task_id, "automation_run": True}),
        ChatSession(chat_id="chat_plain", user_id="u1", extra_data={}),
        ScheduledTaskRun(run_id="run_1", task_id=task.task_id, chat_id="chat_run"),
    ])
    db_session.commit()

    assert svc.delete_task(task.task_id, "u1") is True

    db_session.expire_all()
    deleted = {
        row.chat_id for row in db_session.query(ChatSession).filter(ChatSession.deleted_at.isnot(None))
    }
    assert deleted == {"chat_run", "chat_setup"}
