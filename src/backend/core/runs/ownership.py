"""Own run leases and journal-bound creation, fencing and terminal transitions."""

from __future__ import annotations

import asyncio
import os
import socket
import uuid
from datetime import timedelta
from typing import Any, Dict, Optional

import core.foundation.db.engine as engine
import core.foundation.db.models as models
from core.runs import constants as run_constants
import core.runs.journal.run_journal as run_journal
import core.runs.tasks as tasks
from core.foundation.db.models import ChatRun
from core.foundation.db.threads import run_db
from core.foundation.infra.logging import get_logger
from core.foundation.infra.time import utc_now
from core.runs.journal.run_journal import RunJournal
from core.runs.lease import renew_until_lost
from sqlalchemy import or_
from core.runs.journal.snapshot_json import json_safe

logger = get_logger(__name__)

_WORKER_INSTANCE_ID = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:12]}"


def journal() -> RunJournal:
    # Resolve SessionLocal at call time so tests and alternate runtime profiles
    # can replace the factory without leaving the journal bound to another DB.
    return run_journal.RunJournal(engine.SessionLocal)


def new_worker_owner(run_id: str) -> str:
    return f"{_WORKER_INSTANCE_ID}:{run_id}:{uuid.uuid4().hex[:12]}"


def _run_facts(run_id: str):
    """A run's status and request, or None when it does not exist."""
    with engine.SessionLocal() as db:
        return (
            db.query(models.ChatRun.status, models.ChatRun.request_payload)
            .filter(models.ChatRun.run_id == run_id)
            .first()
        )


async def lease_heartbeat(
    run_id: str,
    owner: str,
    worker: asyncio.Task,
    lease_lost: asyncio.Event,
) -> None:
    """Renew ownership and fence the local coroutine immediately on lease loss."""

    def renew() -> bool:
        return journal().renew(run_id, owner=owner, lease_seconds=run_constants.RUN_LEASE_SECONDS)

    interval = run_constants.RUN_LEASE_HEARTBEAT_SEC
    try:
        run = await asyncio.to_thread(_run_facts, run_id)
        payload = (run.request_payload or {}) if run else {}
        if payload.get("api_key_id") or payload.get("agent_api_scope"):
            # A revoke handled by another worker must also stop a silent model call.
            interval = min(interval, 1.0)
        await renew_until_lost(renew, interval)
        logger.warning("chat_run_lease_lost", run_id=run_id, owner=owner)
    except Exception as exc:  # DB/driver failures must fail closed
        logger.error(
            "chat_run_lease_renew_failed",
            run_id=run_id,
            owner=owner,
            error=str(exc),
            exc_info=True,
        )
    lease_lost.set()
    worker.cancel()


def request_run_stop(
    run_id: str,
    *,
    status: run_constants.RunStatus,
    error_message: Optional[str] = None,
    require_expired_lease: bool = False,
) -> bool:
    """Write an external terminal verdict while retaining the writer fence.

    A compare-and-set on a live run (optionally one whose lease has lapsed); False when it lost.
    """
    if status not in run_constants.TERMINAL_STATUSES:
        raise ValueError(f"not a terminal status: {status}")
    now = utc_now()
    fields: Dict[str, Any] = {"status": status, "completed_at": now}
    if error_message:
        fields["error_message"] = error_message[:1000]
        fields["failure_reason"] = error_message[:1000]
    with engine.SessionLocal() as db:
        query = db.query(models.ChatRun).filter(
            models.ChatRun.run_id == run_id,
            models.ChatRun.status.in_(run_constants.LIVE_STATUSES),
        )
        if require_expired_lease:
            query = query.filter(
                or_(
                    models.ChatRun.lease_owner.is_(None),
                    models.ChatRun.lease_expires_at.is_(None),
                    models.ChatRun.lease_expires_at <= now,
                )
            )
        affected = query.update(fields, synchronize_session=False)
        db.commit()
    return bool(affected)


def _release_terminal_writer(run_id: str, *conditions: Any) -> bool:
    with engine.SessionLocal() as db:
        affected = (
            db.query(models.ChatRun)
            .filter(
                models.ChatRun.run_id == run_id,
                models.ChatRun.status.in_(run_constants.TERMINAL_STATUSES),
                models.ChatRun.writer_slot.isnot(None),
                *conditions,
            )
            .update({"writer_slot": None}, synchronize_session=False)
        )
        db.commit()
    return bool(affected)


def acknowledge_terminal_writer(run_id: str) -> bool:
    """Release the writer fence only after the owning worker has stopped writing."""
    return _release_terminal_writer(run_id)


def acknowledge_never_started_terminal_writer(run_id: str) -> bool:
    """Release a terminal fence only when no worker ever claimed the run.

    A duplicate worker can lose the pending-to-running claim while the real
    worker is active, then observe a concurrent cancellation.  It must not
    release the real worker's fence in that case.  ``started_at IS NULL`` is
    the durable proof that there is no owning worker to wait for.
    """
    return _release_terminal_writer(run_id, models.ChatRun.started_at.is_(None))


async def join_local_worker(
    run_id: str, worker: asyncio.Task, *, cancel: bool, timeout: float, failure_event: str
) -> None:
    """Wait for this process's worker of a stopped run to end, then free its chat.

    ``cancel=False`` lets a cooperative worker finish on its own. Past *timeout* the chat
    stays fenced: a worker that may still write is not declared gone.
    """
    if cancel:
        worker.cancel()
    try:
        await asyncio.wait_for(worker if cancel else asyncio.shield(worker), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        pass
    except Exception as exc:
        logger.warning(failure_event, run_id=run_id, error=str(exc))
    if worker.done():
        await run_db(acknowledge_terminal_writer, run_id)


def release_abandoned_writers() -> int:
    """Free the chats still held by a finished run whose worker is gone.

    Only the worker gives the slot back, once it stopped writing. A worker that died, or a
    run stopped when none was left, never does, and every later message is refused as busy.
    A worker learns of an external verdict within one lease heartbeat, so a run that ended
    a full lease ago without giving its slot back has nobody writing any more.
    """
    now = utc_now()
    local = [run_id for run_id in tasks.process_state().active_runs if tasks.local_worker(run_id)]
    with engine.SessionLocal() as db:
        released = (
            db.query(models.ChatRun)
            .filter(
                models.ChatRun.writer_slot.isnot(None),
                models.ChatRun.status.in_(run_constants.TERMINAL_STATUSES),
                models.ChatRun.updated_at <= now - timedelta(seconds=run_constants.RUN_LEASE_SECONDS),
                or_(models.ChatRun.lease_expires_at.is_(None), models.ChatRun.lease_expires_at <= now),
                models.ChatRun.run_id.notin_(local),
            )
            .update(
                {"writer_slot": None, "updated_at": models.ChatRun.updated_at},
                synchronize_session=False,
            )
        )
        db.commit()
    if released:
        logger.warning("chat_run_abandoned_writers_released", count=released)
    return released


def create_run_record(
    *,
    chat_id: str,
    user_id: str,
    request_payload: Dict[str, Any],
    recovery_snapshot: Optional[Dict[str, Any]] = None,
    on_accept=None,
) -> ChatRun:
    """Durably accept a run before any worker task can be spawned."""
    run_id = f"run_{uuid.uuid4().hex[:16]}"
    message_id = f"msg_{uuid.uuid4().hex[:16]}"
    return journal().accept(
        run_id=run_id,
        message_id=message_id,
        chat_id=chat_id,
        user_id=user_id,
        request_payload=json_safe(request_payload),
        recovery_snapshot=json_safe(recovery_snapshot or {}),
        on_accept=on_accept,
    )


def cancelled_by_user(run_id: str) -> bool:
    """租约被清掉有两种可能：别的 worker 接管了恢复，或者用户按了停止。

    cancel_run 会先把行写成终态 cancelled 再清租约，之后不会再有人接手这一轮 ——
    被围栏的 worker 若也闭嘴，用户已经看到的半截回答就没人落库了。
    """
    try:
        current = _run_facts(run_id)
    except Exception:  # noqa: BLE001 - 读不到就按"别人接管"处理，宁可不写
        return False
    return current is not None and current.status == "cancelled"
