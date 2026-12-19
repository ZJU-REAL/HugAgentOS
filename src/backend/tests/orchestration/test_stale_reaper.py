"""Regression tests for the stale reaper's liveness awareness + terminal-state CAS.

Corresponds to a production incident: age-only reaping killed a 35-minute long task that was
still running tools (the run was marked failed and the SSE was terminated), while the worker
itself was not cancelled and kept running for another 1.5h, overwriting the terminal state
back to completed.
"""

import asyncio
from datetime import datetime, timedelta, timezone

import core.llm.runtime.human_interaction as human_interaction
import core.runs.events.store as run_event_stream
import core.runs.ownership as ownership
import core.runs.runtime as runtime
import core.runs.tasks as tasks
import core.runs.watchdog as watchdog
import pytest
from core.db.models import ChatRun, Job
from core.runs import constants as run_constants
from sqlalchemy.orm import sessionmaker
from tests.db_support import memory_engine, share_factory
from tests.orchestration.conftest import FakeStreamRedis


@pytest.fixture()
def reaper_env(monkeypatch):
    """Isolated in-memory sqlite DB + FakeStreamRedis, all patched into the executor module."""
    engine = memory_engine()
    session_factory = sessionmaker(bind=engine)
    fake_redis = FakeStreamRedis()
    monkeypatch.setattr(run_event_stream, "redis_configured", lambda: True)
    share_factory(monkeypatch, session_factory)
    monkeypatch.setattr("core.runs.events.store.get_redis", lambda **_: fake_redis)
    yield session_factory, fake_redis
    engine.dispose()


def _insert_run(
    session_factory,
    run_id: str,
    *,
    status: str = "running",
    age_sec: float = 0,
    kind: str = "chat",
    lease_seconds: float | None = None,
) -> None:
    began = datetime.now(timezone.utc) - timedelta(seconds=age_sec)
    with session_factory() as db:
        db.add(
            ChatRun(
                run_id=run_id,
                chat_id="chat_test",
                user_id="user_test",
                message_id=f"msg_{run_id}",
                status=status,
                request_payload={"kind": kind},
                lease_owner="remote-worker" if lease_seconds is not None else None,
                lease_expires_at=(
                    datetime.now(timezone.utc) + timedelta(seconds=lease_seconds)
                    if lease_seconds is not None
                    else None
                ),
                started_at=began,
                created_at=began,
            )
        )
        db.commit()


def _insert_job(session_factory, job_id: str, *, chat_id: str, status: str, updated_age_sec: float):
    with session_factory() as db:
        db.add(
            Job(
                job_id=job_id,
                user_id="user_test",
                chat_id=chat_id,
                name="t",
                status=status,
                budget={},
                usage={},
                extra_data={},
                updated_at=datetime.now(timezone.utc) - timedelta(seconds=updated_age_sec),
            )
        )
        db.commit()


def _get_run(session_factory, run_id: str) -> ChatRun:
    with session_factory() as db:
        return db.query(ChatRun).filter(ChatRun.run_id == run_id).first()


def _now_ms() -> int:
    return int(datetime.now(timezone.utc).timestamp() * 1000)


# ─── reap_stale_runs: liveness awareness ───────────────────────────────────────


@pytest.mark.parametrize(
    ("run_id", "age_sec", "stream_age_ms", "lease_seconds", "human_wait", "expected_reaped", "expected_status", "error_substr", "min_stream_len", "expected_owner"),
    [
        pytest.param("run_active", run_constants.STALE_RUN_MAX_AGE_SEC + 300, 5_000, None, False, 0, "running", None, None, None, id="active_over_age_survives"),
        pytest.param("run_quiet", run_constants.STALE_RUN_MAX_AGE_SEC + 300, int(run_constants.STALE_QUIET_SEC * 1000) + 60_000, None, False, 1, "failed", "stalled", 3, None, id="quiet_over_age_reaped"),
        pytest.param("run_nostream", run_constants.STALE_RUN_MAX_AGE_SEC + 300, None, None, False, 1, "failed", None, None, None, id="over_age_without_stream_reaped"),
        pytest.param("run_forever", run_constants.HARD_MAX_AGE_SEC + 300, 1_000, None, False, 1, "failed", "hard max age", None, None, id="hard_max_age_reaps_active"),
        pytest.param("run_human_wait", run_constants.HARD_MAX_AGE_SEC + 300, 1_000, None, True, 0, "running", None, None, None, id="hard_max_age_preserves_human_wait"),
        pytest.param("run_young", 60, None, None, False, 0, "running", None, None, None, id="young_run_untouched"),
        pytest.param("run_remote", run_constants.STALE_RUN_MAX_AGE_SEC + 300, None, 60, False, 0, "running", None, None, "remote-worker", id="valid_cross_process_lease_shields"),
    ],
)
async def test_reap_stale_runs_liveness_rules(
    reaper_env, monkeypatch, run_id, age_sec, stream_age_ms, lease_seconds, human_wait, expected_reaped, expected_status, error_substr, min_stream_len, expected_owner
):
    session_factory, fake_redis = reaper_env
    _insert_run(session_factory, run_id, age_sec=age_sec, lease_seconds=lease_seconds)
    if stream_age_ms is not None:
        fake_redis.seed(run_event_stream.redis_stream_key(run_id), _now_ms() - stream_age_ms)
    if human_wait:
        monkeypatch.setattr(human_interaction, "has_pending", lambda chat_id: bool(chat_id))

    assert await watchdog.reap_stale_runs() == expected_reaped
    run = _get_run(session_factory, run_id)
    assert run.status == expected_status
    if error_substr is not None:
        assert error_substr in run.error_message
    if min_stream_len is not None:
        assert len(fake_redis.streams[run_event_stream.redis_stream_key(run_id)]) >= min_stream_len
    if expected_owner is not None:
        assert run.lease_owner == expected_owner


async def test_reaper_cas_cannot_kill_a_worker_claimed_after_candidate_scan(
    reaper_env, monkeypatch
):
    session_factory, _ = reaper_env
    _insert_run(session_factory, "run_claim_race", age_sec=run_constants.STALE_RUN_MAX_AGE_SEC + 300)

    async def claim_during_activity_probe(_run_id):
        assert ownership.journal().claim("run_claim_race", owner="new-worker", lease_seconds=60)
        return None

    monkeypatch.setattr(watchdog, "_stream_last_write_ms", claim_during_activity_probe)

    assert await watchdog.reap_stale_runs() == 0
    run = _get_run(session_factory, "run_claim_race")
    assert run.status == "running"
    assert run.lease_owner == "new-worker"


# ─── Reaping aligned with in-process task cancellation & cross-process job liveness ───


@pytest.mark.parametrize(
    ("run_id", "job_id", "job_status", "updated_age_sec", "expected_reaped", "expected_status"),
    [
        pytest.param("run_job_wait", "job_live", "running", 5, 0, "running", id="live_job_survives"),
        pytest.param("run_job_dead", "job_stalled", "running", run_constants.STALE_QUIET_SEC + 120, 1, "failed", id="stalled_job_reaped"),
        pytest.param("run_job_done", "job_done", "completed", 5, 1, "failed", id="terminal_job_does_not_shield"),
    ],
)
async def test_quiet_orphan_job_liveness_rules(
    reaper_env, run_id, job_id, job_status, updated_age_sec, expected_reaped, expected_status
):
    """Cross-process job activity shields quiet runs only while running and recently updated."""
    session_factory, _ = reaper_env
    _insert_run(session_factory, run_id, age_sec=run_constants.STALE_RUN_MAX_AGE_SEC + 300)
    _insert_job(session_factory, job_id, chat_id="chat_test", status=job_status, updated_age_sec=updated_age_sec)

    assert await watchdog.reap_stale_runs() == expected_reaped
    assert _get_run(session_factory, run_id).status == expected_status


@pytest.mark.parametrize(
    ("run_id", "age_sec", "kind", "task_done", "expected_reaped", "expected_status", "expected_cancelled", "check_is_cancelled"),
    [
        pytest.param("run_local", run_constants.STALE_RUN_MAX_AGE_SEC + 300, "chat", False, 0, "running", False, False, id="quiet_over_age_live_task_survives"),
        pytest.param("run_done", run_constants.STALE_RUN_MAX_AGE_SEC + 300, "chat", True, 1, "failed", False, False, id="orphan_done_task_reaped"),
        pytest.param("run_local_hard", run_constants.HARD_MAX_AGE_SEC + 300, "chat", False, 1, None, True, False, id="hard_expired_cancels_local_task"),
        pytest.param("run_plan", run_constants.HARD_MAX_AGE_SEC + 300, "plan_execute", False, 1, None, False, True, id="hard_expired_plan_execute_cooperative"),
        pytest.param("run_loop_live", run_constants.HARD_MAX_AGE_SEC + 3600, "autonomous_loop", False, 0, "running", False, False, id="hard_expired_loop_live_task_survives"),
    ],
)
async def test_in_process_task_reaping_rules(
    reaper_env, monkeypatch, run_id, age_sec, kind, task_done, expected_reaped, expected_status, expected_cancelled, check_is_cancelled
):
    session_factory, _ = reaper_env
    _insert_run(session_factory, run_id, age_sec=age_sec, kind=kind)

    if task_done:
        task = asyncio.create_task(asyncio.sleep(0))
        await task
    else:
        task = asyncio.create_task(asyncio.sleep(3600))
    monkeypatch.setitem(tasks.process_state().active_runs, run_id, task)

    assert await watchdog.reap_stale_runs() == expected_reaped
    if expected_cancelled:
        await asyncio.sleep(0)
        assert task.cancelled()
    else:
        if expected_status is not None:
            assert _get_run(session_factory, run_id).status == expected_status
        if not task_done:
            assert not task.cancelled()
        if check_is_cancelled:
            assert runtime.is_run_cancelled(run_id) is True
        if not task_done:
            task.cancel()


# ─── Terminal-state CAS & autonomous_loop orphan rule ──────────────────────────


async def test_late_worker_completion_cannot_overwrite_reaped_run(reaper_env):
    """Second half of the incident: after reaping, a worker's late completed write must be rejected."""
    session_factory, _ = reaper_env
    _insert_run(session_factory, "run_late", age_sec=run_constants.STALE_RUN_MAX_AGE_SEC + 300)
    assert await watchdog.reap_stale_runs() == 1

    won = ownership._finalize_run(
        "run_late", status="completed", completed_at=datetime.now(timezone.utc)
    )
    assert won is False
    run = _get_run(session_factory, "run_late")
    assert run.status == "failed"
    assert "stalled" in run.error_message


async def test_finalize_run_wins_on_live_run(reaper_env):
    session_factory, _ = reaper_env
    _insert_run(session_factory, "run_live", age_sec=10)

    assert ownership._finalize_run("run_live", status="completed") is True
    assert _get_run(session_factory, "run_live").status == "completed"


async def test_hard_expired_orphan_loop_reaped_by_quiet_rule_only(reaper_env):
    """孤儿 loop（进程重启遗留、无活跃 task）不按年龄硬杀，但静默判据照常清理。"""
    session_factory, fake_redis = reaper_env
    _insert_run(
        session_factory,
        "run_loop_orphan",
        age_sec=run_constants.HARD_MAX_AGE_SEC + 3600,
        kind="autonomous_loop",
    )
    fake_redis.seed(run_event_stream.redis_stream_key("run_loop_orphan"), _now_ms() - 5_000)
    assert await watchdog.reap_stale_runs() == 0
    assert _get_run(session_factory, "run_loop_orphan").status == "running"

    fake_redis.seed(
        run_event_stream.redis_stream_key("run_loop_orphan"),
        _now_ms() - int(run_constants.STALE_QUIET_SEC * 1000) - 60_000,
    )
    assert await watchdog.reap_stale_runs() == 1
    run = _get_run(session_factory, "run_loop_orphan")
    assert run.status == "failed"
    assert "stalled" in run.error_message


async def test_is_run_cancelled_true_for_any_terminal_status(reaper_env):
    session_factory, _ = reaper_env
    for status, expected in [
        ("running", False),
        ("cancelled", True),
        ("failed", True),
        ("completed", True),
    ]:
        rid = f"run_st_{status}"
        _insert_run(session_factory, rid, status=status)
        assert runtime.is_run_cancelled(rid) is expected
