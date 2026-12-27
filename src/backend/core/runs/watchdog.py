"""Detect stalled streams and reap expired runs without replacing a live writer."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as _datetime
from datetime import datetime
from typing import Any, AsyncIterator, Callable, Optional

import core.db.engine as engine
import core.db.models as models
import core.llm.runtime.human_interaction as human_interaction
import core.runs.clock as clock
import core.runs.events.writer as writer
import core.runs.ownership as ownership
import core.runs.tasks as tasks
from core.db.threads import run_db, run_in_session
from core.infra.logging import get_logger
from core.runs import constants as run_constants

logger = get_logger(__name__)

_FIRST_RESPONSE_KINDS = frozenset({
    "tool_call_start", "tool_call_delta", "tool_call", "tool_result",
    "tool_pending", "file_confirm", "plan_update", "compaction_progress",
})


# Kinds whose dead workers the run journal's recovery does not settle.
_OWNED_KINDS = (
    run_constants.KIND_PLAN_EXECUTE, run_constants.KIND_AUTONOMOUS_LOOP, "personal_agent_turn",
)


def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    return dt.replace(tzinfo=_datetime.timezone.utc) if dt is not None and dt.tzinfo is None else dt


async def _aiter_with_inactivity_timeout(
    aiter: AsyncIterator[Any], timeout: float, *,
    is_activity: Callable[[Any], bool] | None = None,
    first_response_timeout: float | None = None,
):
    """Yield from an async iterator while enforcing inactivity and optional first-response deadlines."""
    activity_check = is_activity or (lambda _: True)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    first_deadline = loop.time() + first_response_timeout if first_response_timeout is not None else None

    def timeout_error() -> TimeoutError:
        from core.infra.exceptions import FirstResponseTimeoutError

        if first_deadline is not None and loop.time() >= first_deadline:
            return FirstResponseTimeoutError()
        return TimeoutError(f"工作流 {timeout:.0f}s 内无有效输出，已判定为卡死并中止")

    while True:
        effective = min(deadline, first_deadline) if first_deadline is not None else deadline
        remaining = effective - loop.time()
        if remaining <= 0:
            with contextlib.suppress(Exception):
                await aiter.aclose()  # type: ignore[attr-defined]
            raise timeout_error()
        try:
            # A deadline on this task, not a task per chunk (wait_for). The
            # workflow runs in its own producer task (compaction_stream), so
            # stepping it here shares no context with the workflow body.
            async with asyncio.timeout_at(effective):
                item = await aiter.__anext__()
        except StopAsyncIteration:
            return
        except TimeoutError as exc:
            with contextlib.suppress(Exception):
                await aiter.aclose()  # type: ignore[attr-defined]
            raise timeout_error() from exc
        if first_deadline is not None and _is_first_response(item):
            first_deadline = None
        if activity_check(item):
            deadline = loop.time() + timeout
        yield item


def _is_first_response(item: Any) -> bool:
    kind = item.get("type")
    if kind in {"ai_message", "content", "thinking"}:
        return bool(item.get("delta"))
    if kind == "content_replace":
        return bool(item.get("content"))
    return kind in _FIRST_RESPONSE_KINDS


def _is_chat_run_activity(item: Any, chat_id: str) -> bool:
    return item.get("type") != "heartbeat" or human_interaction.has_pending(chat_id)


async def _stream_last_write_ms(run_id: str) -> Optional[int]:
    try:
        return await writer._events().last_write_ms(run_id)
    except Exception as exc:
        logger.warning("chat_run_activity_check_failed", run_id=run_id, error=str(exc))
        return None


def _chat_has_live_job(chat_id: Optional[str], now: datetime) -> bool:
    if not chat_id:
        return False
    try:
        from core.db.models import Job

        cutoff = now - _datetime.timedelta(seconds=run_constants.STALE_QUIET_SEC)
        with engine.SessionLocal() as db:
            return db.query(Job.job_id).filter(
                Job.chat_id == chat_id, Job.status.in_(("pending", "running")), Job.updated_at >= cutoff,
            ).first() is not None
    except Exception:  # noqa: BLE001
        return False


async def reap_stale_runs() -> int:
    """Periodic safety net: fail 'running' runs that are over-age+quiet or exceed hard cap."""
    from core.db.models import ChatSession
    from sqlalchemy import and_, func, or_

    now = clock._utcnow()
    cutoff = now - _datetime.timedelta(seconds=run_constants.STALE_RUN_MAX_AGE_SEC)
    lost_before = now - _datetime.timedelta(seconds=run_constants.RUN_LEASE_SECONDS)
    hard_cutoff = now - _datetime.timedelta(seconds=run_constants.HARD_MAX_AGE_SEC)

    def _stale_candidates(db):
        began = func.coalesce(models.ChatRun.started_at, models.ChatRun.created_at)
        kind = models.ChatRun.request_payload["kind"].as_string()
        lost = models.ChatRun.lease_expires_at < lost_before
        return (
            db.query(
                models.ChatRun.run_id, models.ChatRun.chat_id, models.ChatRun.request_payload,
                models.ChatRun.lease_expires_at, ChatSession.extra_data.label("session_metadata"),
                began.label("began_at"),
            )
            .outerjoin(ChatSession, ChatSession.chat_id == models.ChatRun.chat_id)
            .filter(
                models.ChatRun.status == "running",
                or_(began < cutoff, and_(lost, kind.in_(_OWNED_KINDS))),
            )
            .all()
        )

    candidates = await run_in_session(_stale_candidates)
    if not candidates:
        return 0

    now_ms = int(now.timestamp() * 1000)
    reaped = 0
    for row in candidates:
        rid, cid = row.run_id, row.chat_id
        lease_expires_at = _ensure_utc(row.lease_expires_at)
        began_at = _ensure_utc(row.began_at)
        automation_run = bool((row.session_metadata or {}).get("automation_run"))
        hard_expired = not automation_run and began_at is not None and began_at < hard_cutoff
        if not hard_expired and lease_expires_at is not None and lease_expires_at > now:
            logger.info("chat_run_stale_skip_live_lease", run_id=rid, lease_expires_at=lease_expires_at.isoformat())
            continue
        payload = row.request_payload if isinstance(row.request_payload, dict) else {}
        task = tasks.process_state().active_runs.get(rid)
        task_alive = task is not None and not task.done()
        # Its worker let the lease run out long ago; the journal's recovery leaves these kinds
        # to their owners, so waiting for the age and quiet limits would only delay the news.
        worker_lost = (
            payload.get("kind") in _OWNED_KINDS
            and lease_expires_at is not None and lease_expires_at < lost_before
        )

        if hard_expired and payload.get("kind") == "autonomous_loop":
            if task_alive:
                logger.info("chat_run_stale_skip_loop_inprocess", run_id=rid)
                continue
            hard_expired = False
        if hard_expired and human_interaction.has_pending(cid):
            logger.info("chat_run_stale_skip_human_wait", run_id=rid, chat_id=cid)
            continue
        if not worker_lost and await run_db(_chat_has_live_job, cid, now):
            logger.info("chat_run_stale_skip_live_job", run_id=rid, chat_id=cid)
            continue

        if not hard_expired:
            if task_alive:
                logger.info("chat_run_stale_skip_inprocess", run_id=rid)
                continue
            last_ms = None if worker_lost else await _stream_last_write_ms(rid)
            if last_ms is not None and (now_ms - last_ms) < run_constants.STALE_QUIET_SEC * 1000:
                logger.info("chat_run_stale_skip_active", run_id=rid, quiet_sec=round((now_ms - last_ms) / 1000, 1))
                continue
            reason = (
                "run worker disappeared (stale watchdog)" if worker_lost
                else "run stalled: no stream activity (stale watchdog)"
            )
        else:
            reason = "run exceeded hard max age (stale watchdog)"

        if not await run_db(
            ownership._request_run_stop, rid, status="failed", error_message=reason,
            require_expired_lease=not hard_expired,
        ):
            continue

        await writer._write_terminal_to_stream(rid, chat_id=cid or "", error_text="任务长时间无响应，已被系统中止，请重新发起")
        task = tasks.process_state().active_runs.get(rid)
        if task is not None and not task.done() and payload.get("kind") not in run_constants.COOPERATIVE_KINDS:
            task.cancel()
            try:
                await asyncio.wait_for(task, timeout=2.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
            except Exception as exc:
                logger.warning("stale_reaper_await_failed", run_id=rid, error=str(exc))
            if task.done():
                await run_db(ownership._acknowledge_terminal_writer, rid)
        reaped += 1

    if reaped:
        logger.info("chat_run_stale_reaped", count=reaped)
    return reaped
