"""The job-ledger reminder re-reads a settled ledger only after a job lifecycle commit.

Settled jobs move again only when one of the chat's jobs is created, started, resumed or
ended, or an item of a job that is not running changes status; each of those is announced
after its commit (whoever commits), in every process.
"""
import pytest

from core.infra import change_signal
from core.harness.hooks import HookStage, Invocation
from core.jobs.reminder_hook import JobLedgerHook
from core.jobs.store import JobService


def _reasoning(iteration):
    return Invocation.create(run_id="r", stage=HookStage.TRANSFORM_CONTEXT, operation_name="agent_reasoning",
                             data={"runtime": {"reply_id": "r", "cur_iter": iteration}, "context_items": []})


@pytest.mark.asyncio
async def test_settled_ledger_is_read_again_only_after_a_lifecycle_signal(monkeypatch):
    hook = JobLedgerHook(chat_id="c-ledger", user_id="u")
    reads, ledger = [], [[]]
    monkeypatch.setattr(hook, "_ledger_lines", lambda: reads.append(1) or ledger[0])
    assert await hook(_reasoning(1)) is None
    assert await hook(_reasoning(2)) is None
    assert len(reads) == 1

    ledger[0] = ["- 作业"]
    change_signal.announce(change_signal.job_ledger_key("u", "c-ledger"))  # a job of this chat started somewhere
    first = await hook(_reasoning(3))
    # Something is unsettled: its workers move it in the background, so every boundary re-reads.
    second = await hook(_reasoning(4))
    assert len(reads) == 3
    assert first.patch["context_items"][0]["origin"] == "harness:job_ledger"
    assert second.patch["context_items"]
    ledger[0] = []
    assert await hook(_reasoning(5)) is None
    assert await hook(_reasoning(6)) is None
    assert len(reads) == 4
    change_signal.announce(change_signal.job_ledger_key("u", "other-chat"))
    assert await hook(_reasoning(7)) is None
    assert len(reads) == 4


def _create(svc):
    return svc.create(user_id="u", chat_id="c-life", name="j", script_path="/s.py",
                      script_text="", sandbox_session_id=None)


def test_lifecycle_commits_move_the_ledger_signal(memory_sessions):
    from core.db.models import UserShadow

    with memory_sessions() as db:
        db.add(UserShadow(user_id="u", username="u"))
        db.commit()
    signal = change_signal.watch(change_signal.job_ledger_key("u", "c-life"))
    with memory_sessions() as db:
        start = signal.version
        job = _create(JobService(db))
        assert signal.version == start + 1
        JobService(db).mark_running(job.job_id)
        assert signal.version == start + 2
        JobService(db).finish(job.job_id, "completed")
        assert signal.version == start + 3
        JobService(db).finish(job.job_id, "completed")  # already terminal: nothing changed
        assert signal.version == start + 3


def test_a_callers_transaction_announces_only_when_it_commits(memory_sessions):
    from core.db.models import UserShadow

    with memory_sessions() as db:
        db.add(UserShadow(user_id="u", username="u"))
        db.commit()
        job = _create(JobService(db))
    signal = change_signal.watch(change_signal.job_ledger_key("u", "c-life"))
    with memory_sessions() as db:
        before = signal.version
        JobService(db, commit=False).mark_running(job.job_id)
        assert signal.version == before
        db.commit()
        assert signal.version == before + 1


def _seeded_job(memory_sessions, status):
    from core.db.models import UserShadow

    with memory_sessions() as db:
        db.add(UserShadow(user_id="u", username="u"))
        db.commit()
        svc = JobService(db)
        job = _create(svc)
        svc.seed(job.job_id, [{"key": "a"}, {"key": "b"}])
        if status != "pending":
            svc.mark_running(job.job_id)
        if status not in ("pending", "running"):
            svc.finish(job.job_id, status)
        return job.job_id


def test_an_item_of_a_settled_job_moving_announces(memory_sessions):
    job_id = _seeded_job(memory_sessions, "completed")
    signal = change_signal.watch(change_signal.job_ledger_key("u", "c-life"))
    with memory_sessions() as db:
        before = signal.version
        assert JobService(db).update_item(job_id, "a", status="failed")
        assert signal.version == before + 1
        JobService(db).update_item(job_id, "a", status="failed")  # unchanged status
        JobService(db).update_item(job_id, "a", result={"x": 1})  # no status change
        assert signal.version == before + 1


def test_items_of_a_running_job_do_not_announce(memory_sessions):
    """Its ledger is re-read every boundary anyway; a publish per item would be pure cost."""
    job_id = _seeded_job(memory_sessions, "running")
    signal = change_signal.watch(change_signal.job_ledger_key("u", "c-life"))
    with memory_sessions() as db:
        before = signal.version
        JobService(db).update_item(job_id, "a", status="running", bump_attempts=True)
        JobService(db).update_item(job_id, "a", status="done")
        assert signal.version == before


def test_resuming_a_job_announces(memory_sessions, monkeypatch):
    from core.jobs import state
    from tests.db_support import patch_session_local

    job_id = _seeded_job(memory_sessions, "failed")
    patch_session_local(monkeypatch, memory_sessions, state)
    signal = change_signal.watch(change_signal.job_ledger_key("u", "c-life"))
    before = signal.version
    state.begin_attempt(job_id, "u")  # a first attempt changes nothing the ledger shows
    assert signal.version == before
    with memory_sessions() as db:  # the first attempt's instance is known to have exited
        job = JobService(db).get(job_id)
        meta = dict(job.extra_data or {})
        meta["execution"] = {**meta["execution"], "phase": "exited"}
        job.extra_data = meta
        db.commit()
    state.begin_attempt(job_id, "u", resume=True)
    assert signal.version == before + 1
