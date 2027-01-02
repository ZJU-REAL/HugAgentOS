"""Query, wait for and cancel durable runs."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

import core.foundation.db.engine as engine
import core.foundation.db.models as models
import core.foundation.db.reserved_chats as reserved_chats
import core.runs.events.writer as writer
import core.runs.ownership as ownership
import core.runs.tasks as tasks
from core.foundation.db.models import ChatRun
from core.foundation.db.threads import run_db
from core.foundation.infra.time import utc_now
from core.foundation.observability.request_links import link_request
from core.runs import constants as run_constants


class ChatRunNotFound(Exception):
    pass


class ChatRunPermissionDenied(Exception):
    pass


async def wait_run(run_id: str) -> ChatRun:
    """Wait for a locally launched run and return its durable terminal row.

    Shielding prevents a disconnected non-stream HTTP client from cancelling
    the detached worker. Explicit ``cancel_run`` still targets the registered
    task and keeps the database writer fence until that task has stopped.
    """

    task = tasks.process_state().active_runs.get(run_id)
    if task is not None:
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.done():
                # The waiter (for example a disconnected HTTP request) was
                # cancelled; shielding keeps the worker alive, and the caller
                # must still observe its own cancellation.
                raise
            # Explicit run cancellation stopped the worker; the durable row
            # below is the authoritative outcome.
    run = await run_db(get_run, run_id)
    if run is None:
        raise ChatRunNotFound(f"chat run {run_id} not found")
    if run.status in run_constants.LIVE_STATUSES:
        raise RuntimeError(f"chat run {run_id} lost its local worker before completion")
    return run


def get_run(run_id: str) -> Optional[ChatRun]:
    """Read one run row (blocking; async callers go through ``run_db``)."""
    with engine.SessionLocal() as db:
        return db.query(models.ChatRun).filter(models.ChatRun.run_id == run_id).first()


def is_run_cancelled(run_id: str) -> bool:
    """Polled by cooperative workers: the chat worker every ``CANCEL_VISIBILITY_SEC``
    while streaming, plan mode on its ~15s heartbeat, loops between steps; see
    ``cancel_run`` for why. Blocking — async callers go through ``run_db``.

    Any terminal state stops the worker (not just ``cancelled``): a run reaped
    to ``failed`` by the stale reaper must also make the cooperative worker stop
    itself as soon as possible, or we get the split-brain of "DB says dead, task
    keeps running". The worker itself only writes the terminal state during
    wrap-up, so any terminal state seen while polling must come from an external
    verdict.
    """
    with engine.SessionLocal() as db:
        row = db.query(models.ChatRun.status).filter(models.ChatRun.run_id == run_id).first()
        return bool(row and row[0] in run_constants.TERMINAL_STATUSES)


def _claim_cancellation(
    run_id: str,
    *,
    user_id: str,
    stop_terminal_worker: bool,
    cancel_guard: Optional[Callable[[Any], bool]],
) -> Optional[ChatRun]:
    """Write the cancelled state; returns the run, or None when there is nothing to stop."""
    run = get_run(run_id)
    if run is None:
        raise ChatRunNotFound(f"chat run {run_id} not found")
    if run.user_id != user_id:
        raise ChatRunPermissionDenied(f"run {run_id} owned by another user")
    already_cancelled = stop_terminal_worker and run.status == "cancelled"
    if run.status not in run_constants.LIVE_STATUSES and not already_cancelled:
        return None

    if already_cancelled and cancel_guard is not None:
        # Even terminal-worker cleanup needs current caller ownership. Release
        # the short guard transaction before stream or worker operations.
        with engine.SessionLocal() as db:
            if not cancel_guard(db):
                return None

    if not already_cancelled and not ownership.journal().cancel(
        run_id,
        reason="user cancelled",
        **({"cancel_guard": cancel_guard} if cancel_guard is not None else {}),
    ):
        # Race: the worker/reaper just beat us to writing the terminal state — treat as "no longer running".
        return None
    return run


async def cancel_run(
    run_id: str,
    *,
    user_id: str,
    stop_terminal_worker: bool = False,
    cancel_guard: Optional[Callable[[Any], bool]] = None,
) -> bool:
    """Mark status=cancelled. Idempotent on terminal runs.

    For chat-run kinds (regular chat / plan-generate) we forcefully cancel the
    underlying asyncio task — these don't hold long-lived per-step HTTP MCP
    clients so anyio cancel propagation is safe.

    For plan-execute kinds we DO NOT call task.cancel(). plan_mode polls
    is_run_cancelled() between LLM streaming heartbeats and self-cancels
    inside its own task. Cross-task task.cancel() on a plan-execute worker
    risks an anyio cancel-scope deadlock: the worker holds per-step
    streamable_http MCP clients whose internal SSE tasks may be blocked on
    socket recv at cancel time, causing anyio's _deliver_cancellation to
    self-reschedule every 10ms and starve the whole event loop.
    """
    run = await run_db(
        _claim_cancellation,
        run_id,
        user_id=user_id,
        stop_terminal_worker=stop_terminal_worker,
        cancel_guard=cancel_guard,
    )
    if run is None:
        return False
    await link_request(run_id, "cancel")

    cooperative = _run_kind(run) in run_constants.COOPERATIVE_KINDS
    worker = tasks.local_worker(run_id)
    if cooperative or worker is None:
        # A cooperative worker is fenced by the cancelled row and deliberately stays silent
        # when its heartbeat cancels it, and a worker of another process (or none after a
        # restart) reports nothing here. Project the authoritative cancellation ourselves,
        # so followers never wait on the old task.
        await writer.write_terminal_to_stream(
            run_id,
            chat_id=run.chat_id,
            error_text="任务已被用户取消",
            cancelled=True,
        )
    if worker is not None:
        await ownership.join_local_worker(
            run_id,
            worker,
            cancel=not cooperative,
            timeout=20.0 if cooperative else 2.0,
            failure_event="cancel_run_await_failed",
        )
    return True


def _run_kind(run: ChatRun) -> Any:
    payload = run.request_payload if isinstance(run.request_payload, dict) else {}
    return payload.get("kind")


def get_active_run_for_chat(chat_id: str, user_id: str) -> Optional[ChatRun]:
    """Backing query for GET /v1/chats/{chat_id}/active-run."""
    with engine.SessionLocal() as db:
        rows = (
            db.query(models.ChatRun)
            .filter(
                models.ChatRun.chat_id == chat_id,
                models.ChatRun.user_id == user_id,
                (
                    models.ChatRun.status.in_(run_constants.LIVE_STATUSES)
                    | (models.ChatRun.writer_slot.isnot(None))
                ),
            )
            .order_by(models.ChatRun.created_at.desc())
            .all()
        )
        for row in rows:
            if _run_kind(row) not in run_constants.BACKGROUND_RUN_KINDS:
                return row
        return None


def list_active_runs_for_user(user_id: str, recent_seconds: int = 0) -> Tuple[List[Any], List[str]]:
    """Backing query for GET /v1/chats/active-runs.

    Returns one live run per chat (``run_id``, ``chat_id``, ``status``, ``started_at``): only genuinely live rows (``pending`` /
    ``running``) qualify. The per-chat probe additionally accepts a lingering
    ``writer_slot`` so a reconnecting client can clean its own zombie UI up;
    this listing feeds the sidebar's "still running" dot, where a terminal row
    must not light anything.

    With ``recent_seconds`` it also returns the chats whose runs started in that
    window, newest first, so a page finds a chat started elsewhere (Personal
    Agent, API, another device) even when its run ended between two checks.
    """
    since = utc_now() - timedelta(seconds=min(recent_seconds, run_constants.MAX_RECENT_RUN_SECONDS))
    # Two narrow, disjoint reads instead of ``live OR recent``: an OR across columns
    # cannot use either index, so it walked (and JSON-decoded) every run this user
    # ever had on each sidebar poll. The live half uses (user_id, status), the
    # recent half (user_id, created_at) and skips live rows the first half has.
    live = models.ChatRun.status.in_(run_constants.LIVE_STATUSES)
    conditions = [live]
    if recent_seconds:
        conditions.append((models.ChatRun.created_at >= since) & ~live)
    # Polled by every open sidebar: the request payloads (whole user messages) stay in
    # the database, only their kind is read.
    listed = (
        models.ChatRun.run_id,
        models.ChatRun.chat_id,
        models.ChatRun.status,
        models.ChatRun.started_at,
        models.ChatRun.created_at,
        models.ChatRun.request_payload["kind"].as_string().label("kind"),
    )
    rows: List[Any] = []
    with engine.SessionLocal() as db:
        for condition in conditions:
            rows.extend(
                db.query(*listed).filter(
                    models.ChatRun.user_id == user_id,
                    condition,
                    # Module-owned chats (Personal Agent) never belong in the ordinary sidebar.
                    reserved_chats.ordinary_chat_filter(models.ChatRun.chat_id),
                )
            )
    rows.sort(key=lambda row: row.created_at, reverse=True)
    latest_per_chat: Dict[str, Any] = {}
    recent: Dict[str, None] = {}
    for row in rows:
        if row.kind in run_constants.BACKGROUND_RUN_KINDS:
            continue
        if row.status in run_constants.LIVE_STATUSES:
            latest_per_chat.setdefault(row.chat_id, row)
        if recent_seconds and row.created_at >= since:
            recent.setdefault(row.chat_id)
    return list(latest_per_chat.values()), list(recent)
