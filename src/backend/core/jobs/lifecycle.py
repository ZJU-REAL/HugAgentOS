"""Public job lifecycle API backed by service-owned managed sandbox processes."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

import core.jobs.execution.callback as callback
import core.jobs.execution.owner as owner
import core.jobs.execution.process as process
import core.jobs.execution.supervisor as supervisor
import core.jobs.notifications as notifications
from core.foundation.db.threads import run_db, run_in_session
from core.jobs import attempts
from core.jobs import constants as job_constants
from core.jobs.constants import LIVE, TERMINAL
from core.jobs.store import JobService, JobSubmission

logger = logging.getLogger(__name__)


async def _launch(jid, user_id, *, resume=False, sandbox_launch=None):
    # The one step kept on the loop: a cancel must never see this attempt without its launch.
    attempt = attempts.begin_attempt(jid, user_id, resume=resume)
    process_state().launches[jid] = asyncio.current_task()
    execution = None
    try:
        execution = await asyncio.wait_for(
            process.launch(await run_db(attempts.snapshot, jid), sandbox_launch), timeout=90
        )
        entry = supervisor.attach(execution)
        # Confirmation is a runner callback, or a verified terminal receipt.
        await asyncio.wait_for(entry.ready.wait(), timeout=job_constants.STARTUP_SECONDS + 20)
        row = await run_db(attempts.snapshot, jid)
        if row["status"] not in ("running", "completed"):
            raise RuntimeError(row["error"] or "作业未能启动")
        return jid
    except Exception as exc:
        row = await run_db(attempts.snapshot, jid)
        if execution is not None and row["status"] not in ("running", "completed", "cancelled"):
            # The runner started but its first callback never confirmed the base:
            # the sandbox network may have changed, so the next job probes again.
            callback.forget_callback_base(
                session_id=execution.request.session_id,
                user_id=execution.request.user_id,
                sandbox_launch=sandbox_launch,
                base=execution.callback_base,
            )
        phase = row["meta"]["execution"].get("phase")
        if phase == "preparing":
            await run_db(attempts.save_execution, jid, attempt, phase="not_started")
        elif phase in ("launching", "launched"):
            await run_db(attempts.save_execution, jid, attempt, phase="unknown")
        if row["status"] in LIVE:
            await run_db(
                attempts.finish,
                jid,
                attempt,
                "failed",
                f"作业启动失败：{type(exc).__name__}: {exc}",
            )
        raise
    finally:
        process_state().launches.pop(jid, None)


@owner.owned
async def start_job(submission: JobSubmission, *, sandbox_launch=None) -> str:
    jid = await run_in_session(lambda db: JobService(db).create(submission).job_id)
    return await _launch(jid, submission.user_id, sandbox_launch=sandbox_launch)


@owner.owned
async def run_and_wait(job_row_id, *, detach_after=0.0):
    return await supervisor.wait(job_row_id, detach_after)


@owner.owned
async def cancel_job(job_row_id, *, user_id):
    try:
        row = await run_db(attempts.snapshot, job_row_id)
    except ValueError:
        return False
    if row["user_id"] != user_id:
        return False
    execution = row["meta"].get("execution") or {}
    attempt = execution.get("attempt_id")
    if not attempt:
        # Legacy nohup jobs have no attributable process handle. Never broad-kill
        # another job or claim to have stopped a process we cannot identify.
        def _cancel_legacy_job(db):
            JobService(db).finish(
                job_row_id, "cancelled", error="旧作业已撤销回调权限，进程状态无法确认"
            )

        await run_in_session(_cancel_legacy_job)
        raise RuntimeError("旧作业已撤销回调权限，但无持久进程引用，无法确认停止；请勿自动重跑")
    await run_db(attempts.finish, job_row_id, attempt, "cancelled", "用户取消", require_owner=False)
    await run_db(attempts.take_control, job_row_id, attempt)
    launching = process_state().launches.get(job_row_id)
    if launching:
        await asyncio.gather(asyncio.shield(launching), return_exceptions=True)
    # The launch may have moved on, or finished, since the row was first read.
    row = await run_db(attempts.snapshot, job_row_id)
    execution = row["meta"]["execution"]
    if execution.get("phase") in ("not_started", "exited"):
        return True
    try:
        if not await supervisor.interrupt(job_row_id):
            managed = await process.recover(row)
            if not await managed.stop():
                raise RuntimeError("作业执行权已转移")
    except Exception as exc:
        raise RuntimeError("已撤销作业回调权限，但无法确认原进程停止；禁止重复续跑") from exc
    return True


@owner.owned
async def resume_job(job_row_id, *, user_id, sandbox_launch=None):
    try:
        if (await run_db(attempts.snapshot, job_row_id))["status"] in TERMINAL:
            await supervisor.wait(job_row_id)
        await _launch(job_row_id, user_id, resume=True, sandbox_launch=sandbox_launch)
        return {"ok": True, "job_id": job_row_id}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@owner.owned
async def reap_orphan_jobs():
    count = 0
    for jid in await run_db(attempts.claim_expired):
        if jid in supervisor.process_state().entries:
            continue
        row = await run_db(attempts.snapshot, jid)
        attempt = row["meta"]["execution"]["attempt_id"]
        try:
            managed = await process.recover(row)
            supervisor.attach(managed)
        except Exception as exc:
            preparing = row["meta"]["execution"].get("phase") == "preparing"
            await run_db(
                attempts.save_execution,
                jid,
                attempt,
                phase="not_started" if preparing else "unknown",
            )
            await run_db(
                attempts.finish,
                jid,
                attempt,
                "interrupted",
                "执行实例失联，已撤销旧回调权限；确认原进程退出后才能 resume：" + str(exc),
            )
            await notifications.wake_on_finish(jid)
        count += 1
    return count


async def resume_running_jobs():
    owner.bind()
    return await reap_orphan_jobs()


async def run_job_reaper_loop():
    owner.bind()
    try:
        while True:
            try:
                await reap_orphan_jobs()
            except Exception as exc:
                logger.warning("Job reconciliation failed: %s", type(exc).__name__)
            await asyncio.sleep(15)
    finally:
        await supervisor.shutdown()


@dataclass
class RuntimeState:
    launches: dict[str, asyncio.Task] = field(default_factory=dict)


_STATE = RuntimeState()


def process_state() -> RuntimeState:
    return _STATE
