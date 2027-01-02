"""Service-owned execution monitors: handshake, budgets, receipts and cancellation."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime

import core.jobs.notifications as notifications
from core.foundation.db.threads import run_db
from core.jobs import attempts
from core.jobs import constants as job_constants
from core.jobs.constants import TERMINAL
from core.jobs.execution.process import Execution

logger = logging.getLogger(__name__)
PROGRESS_WAKE_SECONDS = 300.0


def _notify(coro):
    async def deliver():
        try:
            await asyncio.wait_for(coro, timeout=120)
        except Exception as exc:
            logger.warning("Job notification failed: %s", type(exc).__name__)

    task = asyncio.create_task(deliver())
    process_state().notifications.add(task)
    task.add_done_callback(process_state().notifications.discard)


@dataclass
class Entry:
    execution: Execution
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None


def attach(execution):
    jid = execution.job_id
    if jid in process_state().entries:
        raise RuntimeError("Job already has an execution monitor")
    entry = Entry(execution)
    process_state().entries[jid] = entry
    entry.task = asyncio.create_task(_monitor(entry))
    entry.task.add_done_callback(lambda task: task.exception() if not task.cancelled() else None)
    return entry


async def interrupt(jid):
    entry = process_state().entries.get(jid)
    if entry:
        if not await entry.execution.stop():
            raise RuntimeError("作业执行权已转移，无法确认停止")
        return True
    return False


async def wait(jid, timeout=0):
    entry = process_state().entries.get(jid)
    if entry:
        try:
            if timeout > 0:
                return await asyncio.wait_for(asyncio.shield(entry.task), timeout)
            return await asyncio.shield(entry.task)
        except asyncio.TimeoutError:
            return {"status": "detached"}
    return await run_db(_outcome, jid)


def _outcome(jid):
    row = attempts.snapshot(jid)
    return {"status": row["status"], "stats": row["stats"], "error": row["error"]}


async def _settle_exit(execution, row, result):
    jid, attempt = execution.job_id, execution.attempt_id
    # A transport/status error is uncertain, not evidence the process exited.
    if result.get("error"):
        await run_db(attempts.save_execution, jid, attempt, phase="unknown")
        await run_db(
            attempts.finish,
            jid,
            attempt,
            "interrupted",
            "进程状态查询失败，原执行状态待确认；禁止自动重跑",
        )
        return
    await run_db(attempts.save_execution, jid, attempt, phase="exited")
    if row["status"] in TERMINAL:
        return
    receipt = await asyncio.wait_for(execution.receipt(), timeout=10)
    if receipt:
        await run_db(attempts.finish, jid, attempt, receipt["status"], receipt.get("error", ""))
    else:
        detail = await asyncio.wait_for(execution.log(), timeout=15)
        await run_db(
            attempts.finish,
            jid,
            attempt,
            "failed",
            f"作业进程退出但未留下完成回执（exit={result.get('exit_code')}）：{detail}",
        )


class _OwnershipMoved(Exception):
    """Another worker or attempt took the job over; its process is no longer ours to stop."""


class _Watch:
    """One monitor's view of its job: what it last did and when."""

    def __init__(self, entry: Entry):
        self.entry = entry
        self.execution = entry.execution
        self.jid, self.attempt = entry.execution.job_id, entry.execution.attempt_id
        self.started = self.last_wake = time.monotonic()
        self.last_renew = self.last_ui = 0.0
        self.last_settled = -1

    async def _give_up(self, reason: str):
        await self.execution.release()
        raise _OwnershipMoved(reason)

    async def _stop(self, reason: str) -> bool:
        await self.execution.stop()
        await run_db(attempts.finish, self.jid, self.attempt, "failed", reason)
        return True

    async def tick(self) -> bool:
        """Observe the process once and act on it; True when there is nothing left to watch."""
        row = await run_db(attempts.watched, self.jid)
        owned = row["meta"].get("execution", {})
        if owned.get("attempt_id") != self.attempt:
            await self._give_up("执行批次已转移")
        if owned.get("owner") != attempts.OWNER:
            await self._give_up("监控租约已转移")
        if row["status"] == "running":
            self.entry.ready.set()
        result = await asyncio.wait_for(self.execution.poll(), timeout=10)
        if result.get("status") == "exited" or result.get("error"):
            await _settle_exit(self.execution, row, result)
            return True
        if row["status"] in TERMINAL:
            await self.execution.stop()
            return True
        current = time.monotonic()
        if row["status"] == "pending" and current - self.started > job_constants.STARTUP_SECONDS:
            return await self._stop("作业启动超时：未收到运行回执，已停止该执行实例")
        running_for = attempts.now() - datetime.fromisoformat(owned["started_at"])
        if running_for.total_seconds() > row["budget"].get("max_seconds", 7200):
            return await self._stop("超出墙钟预算，已停止作业进程")
        if current - self.last_renew >= 10:
            await self._renew(current, row["session_id"])
        await self._report(current, row)
        return False

    async def _renew(self, current: float, session_id: str) -> None:
        if not await run_db(attempts.renew, self.jid, self.attempt):
            # Ownership moved after a lease expired. Do not kill the new owner's command.
            await self._give_up("监控租约已转移")
        self.last_renew = current
        touch = getattr(self.execution.provider, "touch_session", None)
        if touch:
            await asyncio.wait_for(touch(session_id), timeout=5)

    async def _report(self, current: float, row: dict) -> None:
        """Show progress on the card, and wake the chat at the interval the job asked for."""
        params = row["meta"].get("start_params", {})
        interval = params.get("progress_wake_sec", PROGRESS_WAKE_SECONDS)
        wake_due = interval > 0 and current - self.last_wake >= interval
        ui_due = current - self.last_ui >= 5
        if not (wake_due or ui_due):
            return
        row = await run_db(attempts.snapshot, self.jid)
        stats = row["stats"]
        if ui_due:
            notifications.emit_progress(row["chat_id"], f"作业进行中 done={stats['done']}")
            notifications.emit_ui_progress(row["chat_id"], self.jid, row["name"], stats)
            self.last_ui = current
        if wake_due:
            self.last_wake = current
            stalled = self.last_settled >= 0 and stats["settled"] <= self.last_settled
            self.last_settled = stats["settled"]
            _notify(
                notifications.wake_on_progress(
                    self.jid, stats=stats, budget_left=row["budget_left"], stalled=stalled
                )
            )


async def _stop_or_mark_unknown(watch: _Watch, status: str, stopped: str, uncertain: str) -> None:
    """End a job whose monitor cannot go on, saying whether its process is known to have exited."""
    jid, attempt = watch.jid, watch.attempt
    try:
        await watch.execution.stop()
        await run_db(attempts.finish, jid, attempt, status, stopped)
    except Exception:
        await run_db(attempts.save_execution, jid, attempt, phase="unknown")
        await run_db(attempts.finish, jid, attempt, "interrupted", uncertain)


async def _monitor(entry: Entry):
    watch = _Watch(entry)
    jid = watch.jid
    try:
        while not await watch.tick():
            await asyncio.sleep(0.5)
    except _OwnershipMoved as moved:
        return {"status": "interrupted", "error": str(moved)}
    except asyncio.CancelledError:
        await _stop_or_mark_unknown(
            watch,
            "interrupted",
            "服务停止，作业已中断，可显式续跑",
            "服务停止，原进程退出状态待确认",
        )
        raise
    except Exception as exc:
        kind = type(exc).__name__
        logger.warning("Job monitor failed job=%s type=%s", jid, kind, exc_info=True)
        await _stop_or_mark_unknown(
            watch, "failed", f"作业监控失败：{kind}", "作业监控失联，原执行状态待确认"
        )
    finally:
        entry.ready.set()
        if process_state().entries.get(jid) is entry:
            process_state().entries.pop(jid)
    outcome = await run_db(_outcome, jid)
    _notify(notifications.wake_on_finish(jid))
    return outcome


async def shutdown():
    tasks = [entry.task for entry in list(process_state().entries.values())]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    notices = list(process_state().notifications)
    for notice in notices:
        notice.cancel()
    await asyncio.gather(*notices, return_exceptions=True)


@dataclass
class SupervisorState:
    entries: dict[str, Entry] = field(default_factory=dict)
    notifications: set[asyncio.Task] = field(default_factory=set)


_STATE = SupervisorState()


def process_state() -> SupervisorState:
    return _STATE
