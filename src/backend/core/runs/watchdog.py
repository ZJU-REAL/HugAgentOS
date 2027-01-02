"""Reap expired runs without replacing a live writer."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, List, Optional

import core.agent.interaction.human_interaction as human_interaction
import core.foundation.db.engine as engine
import core.runs.events.store as store
import core.runs.events.writer as writer
import core.runs.ownership as ownership
import core.runs.tasks as tasks
from core.foundation.db.models import ChatRun, ChatSession, Job
from core.foundation.db.threads import run_db, run_in_session
from core.foundation.infra.logging import get_logger
from core.foundation.infra.time import as_utc, utc_now
from core.runs import constants as run_constants
from sqlalchemy import and_, func, or_

logger = get_logger(__name__)


@dataclass(frozen=True)
class _Suspect:
    """A running run that is over age, or whose worker let its lease lapse."""

    run_id: str
    chat_id: Optional[str]
    kind: Optional[str]
    # Past the hard age limit; automation runs have none.
    hard_expired: bool
    lease_expires_at: Optional[datetime]
    # Its worker let the lease run out long ago; the journal's recovery leaves these kinds
    # to their owners, so waiting for the age and quiet limits would only delay the news.
    worker_lost: bool


@dataclass(frozen=True)
class _Verdict:
    reason: str
    # A hard-expired run is stopped even while somebody still holds its lease.
    require_expired_lease: bool


def _suspects(db, now: datetime) -> List[_Suspect]:
    cutoff = now - timedelta(seconds=run_constants.STALE_RUN_MAX_AGE_SEC)
    lost_before = now - timedelta(seconds=run_constants.RUN_LEASE_SECONDS)
    hard_cutoff = now - timedelta(seconds=run_constants.HARD_MAX_AGE_SEC)
    began = func.coalesce(ChatRun.started_at, ChatRun.created_at)
    kind = ChatRun.request_payload["kind"].as_string()
    rows = (
        db.query(
            ChatRun.run_id,
            ChatRun.chat_id,
            ChatRun.lease_expires_at,
            ChatSession.extra_data.label("session_metadata"),
            began.label("began_at"),
            kind.label("kind"),
        )
        .outerjoin(ChatSession, ChatSession.chat_id == ChatRun.chat_id)
        .filter(
            ChatRun.status == "running",
            or_(
                began < cutoff,
                and_(
                    ChatRun.lease_expires_at < lost_before,
                    kind.in_(run_constants.WATCHDOG_KINDS),
                ),
            ),
        )
        .all()
    )
    found = []
    for row in rows:
        expires, began_at = as_utc(row.lease_expires_at), as_utc(row.began_at)
        automation = bool((row.session_metadata or {}).get("automation_run"))
        found.append(
            _Suspect(
                run_id=row.run_id,
                chat_id=row.chat_id,
                kind=row.kind,
                hard_expired=not automation and began_at is not None and began_at < hard_cutoff,
                lease_expires_at=expires,
                worker_lost=row.kind in run_constants.WATCHDOG_KINDS
                and expires is not None
                and expires < lost_before,
            )
        )
    return found


def _chat_has_live_job(chat_id: Optional[str], now: datetime) -> bool:
    if not chat_id:
        return False
    try:
        cutoff = now - timedelta(seconds=run_constants.STALE_QUIET_SEC)
        with engine.SessionLocal() as db:
            live = db.query(Job.job_id).filter(
                Job.chat_id == chat_id,
                Job.status.in_(("pending", "running")),
                Job.updated_at >= cutoff,
            )
            return live.first() is not None
    except Exception:  # noqa: BLE001
        return False


async def _quiet_seconds(run_id: str, now: datetime) -> Optional[float]:
    """How long the run's event log has been silent; None when nobody can tell."""
    try:
        last_ms = await store.get_run_event_stream().last_write_ms(run_id)
    except Exception as exc:
        logger.warning("chat_run_activity_check_failed", run_id=run_id, error=str(exc))
        return None
    return None if last_ms is None else (int(now.timestamp() * 1000) - last_ms) / 1000


async def _judge(run: _Suspect, now: datetime) -> Optional[_Verdict]:
    """Why this run must be stopped, or None while something still speaks for it."""

    def spared(event: str, **details: Any) -> None:
        logger.info(event, run_id=run.run_id, **details)

    hard_expired = run.hard_expired
    if not hard_expired and run.lease_expires_at is not None and run.lease_expires_at > now:
        return spared("chat_run_stale_skip_live_lease", lease_expires_at=run.lease_expires_at.isoformat())
    working_here = tasks.local_worker(run.run_id) is not None
    if hard_expired and run.kind == run_constants.KIND_AUTONOMOUS_LOOP:
        if working_here:
            return spared("chat_run_stale_skip_loop_inprocess")
        hard_expired = False
    if hard_expired and human_interaction.has_pending(run.chat_id):
        return spared("chat_run_stale_skip_human_wait", chat_id=run.chat_id)
    if not run.worker_lost and await run_db(_chat_has_live_job, run.chat_id, now):
        return spared("chat_run_stale_skip_live_job", chat_id=run.chat_id)
    if hard_expired:
        return _Verdict("run exceeded hard max age (stale watchdog)", require_expired_lease=False)
    if working_here:
        return spared("chat_run_stale_skip_inprocess")
    if run.worker_lost:
        return _Verdict("run worker disappeared (stale watchdog)", require_expired_lease=True)
    quiet = await _quiet_seconds(run.run_id, now)
    if quiet is not None and quiet < run_constants.STALE_QUIET_SEC:
        return spared("chat_run_stale_skip_active", quiet_sec=round(quiet, 1))
    return _Verdict(
        "run stalled: no stream activity (stale watchdog)", require_expired_lease=True
    )


async def _stop(run: _Suspect, verdict: _Verdict) -> bool:
    if not await run_db(
        ownership.request_run_stop,
        run.run_id,
        status="failed",
        error_message=verdict.reason,
        require_expired_lease=verdict.require_expired_lease,
    ):
        return False
    await writer.write_terminal_to_stream(
        run.run_id,
        chat_id=run.chat_id or "",
        error_text="任务长时间无响应，已被系统中止，请重新发起",
    )
    worker = tasks.local_worker(run.run_id)
    if worker is not None and run.kind not in run_constants.COOPERATIVE_KINDS:
        await ownership.join_local_worker(
            run.run_id, worker, cancel=True, timeout=2.0, failure_event="stale_reaper_await_failed"
        )
    return True


async def reap_stale_runs() -> int:
    """Periodic safety net: fail 'running' runs that are over-age+quiet or exceed hard cap."""
    now = utc_now()
    reaped = 0
    for run in await run_in_session(_suspects, now):
        verdict = await _judge(run, now)
        if verdict is not None and await _stop(run, verdict):
            reaped += 1
    if reaped:
        logger.info("chat_run_stale_reaped", count=reaped)
    return reaped
