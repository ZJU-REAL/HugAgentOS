"""Items a job was working on when it stopped are resumed, exported and counted again."""

import core.jobs.store as store
import pytest
from core.foundation.db.models import Job
from core.jobs import attempts, tool_queries
from tests.db_support import memory_engine, patch_session_local, session_factory


@pytest.fixture
def jobs(monkeypatch):
    engine = memory_engine()
    factory = patch_session_local(monkeypatch, session_factory(engine), attempts)
    yield factory
    engine.dispose()


def _job(factory, *, status="running"):
    with factory() as db:
        svc = store.JobService(db)
        job = svc.create(
            store.JobSubmission(
                user_id="u",
                chat_id="c",
                name="n",
                script_path="/s",
                script_text="x" * 10,
                sandbox_session_id="s",
            )
        )
        svc.seed(job.job_id, [{"key": "a"}, {"key": "b"}])
        svc.update_item(job.job_id, "a", status="running")
        svc.update_item(job.job_id, "b", status="done", result={"v": 1})
        job.status = status
        db.commit()
        return job.job_id


@pytest.mark.parametrize("status", ["interrupted", "cancelled", "failed"])
def test_stopping_a_job_returns_its_running_items(jobs, status):
    job_id = _job(jobs)
    with jobs() as db:
        store.JobService(db).finish(job_id, status)
        exported = tool_queries.ledger_rows(db, job_id, "u", "")
    assert {row["key"]: row["status"] for row in exported["rows"]} == {"a": "pending", "b": "done"}
    assert exported["stats"]["pending"] == 1 and exported["stats"]["running"] == 0


def test_resuming_an_older_interrupted_job_returns_its_running_items(jobs):
    job_id = _job(jobs, status="interrupted")
    with jobs() as db:
        job = db.get(Job, job_id)
        job.extra_data = {**job.extra_data, "execution": {"attempt_id": "old", "phase": "exited"}}
        db.commit()
    attempts.begin_attempt(job_id, "u", resume=True)
    with jobs() as db:
        assert [row["key"] for row in store.JobService(db).pending(job_id)] == ["a"]


def test_the_monitor_tick_reads_no_script_and_counts_no_items(jobs):
    from sqlalchemy import event

    job_id, statements = _job(jobs), []
    engine = jobs.kw["bind"]
    event.listen(engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    row = attempts.watched(job_id)
    assert row["status"] == "running" and row["session_id"] == "s" and row["budget"]["max_seconds"]
    assert len(statements) == 1 and "script_text" not in statements[0]
