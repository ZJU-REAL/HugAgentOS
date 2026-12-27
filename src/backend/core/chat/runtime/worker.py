"""Own one chat worker lifecycle and coordinate its persistence phases."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as _datetime
import time
from typing import Any, Dict, List, Optional

from core.harness.registry.chat_execution import stream_chat_workflow
from core.db.threads import run_db
import core.harness.hooks as hooks
import core.runs.events.writer as writer
import core.runs.ownership as ownership
import core.runs.runtime as runtime
from core.runs import constants as run_constants
import core.runs.watchdog as watchdog
import core.runs.journal as run_journal
from core.infra.background import spawn
from core.infra.logging import get_logger
from core.runs.tool_effects import errors

from core.chat.runtime import chunks, failure, opening, pauses, snapshots
from core.chat.runtime.turn_state import TurnState

logger = get_logger(__name__)


async def _ensure_live(turn) -> None:
    """Stop the chunk loop once the run is no longer ours to continue.

    One ownership read serves both this check and the event fence, at most
    once per ``CANCEL_VISIBILITY_SEC``: a held lease implies a live status. Only
    when the lease is gone is the status read, to tell an external terminal
    verdict (the cancellation path, which saves the partial answer) from a
    takeover (fenced, which must not touch the row).
    """
    try:
        await turn.offsets.prove_ownership()
    except run_journal.RunLeaseLost:
        if await run_db(runtime.is_run_cancelled, turn.run_id):
            raise asyncio.CancelledError from None
        raise


async def _claim_run(
    turn, *, journal_owner: Optional[str], recovering: bool
) -> tuple[bool, Optional[_datetime.datetime]]:
    """Take the run's lease: (owned, when this worker marked it running).

    本轮的墙钟起点：认领这一轮的 worker 手里就有它；只有接管别人未完成的
    那一轮时才需要回库里取（见 _run_started_at_ms）。
    """
    claimed_at: Optional[_datetime.datetime] = None
    if not recovering:
        claimed_at = await run_db(ownership._claim_run_execution, turn.run_id)
        if claimed_at is None:
            await run_db(ownership._acknowledge_never_started_terminal_writer, turn.run_id)
            return False, None

    turn.owner = journal_owner or ownership.new_worker_owner(turn.run_id)
    turn.journal = ownership.journal()
    if not await run_db(
        turn.journal.claim,
        turn.run_id,
        owner=turn.owner,
        lease_seconds=run_constants.RUN_LEASE_SECONDS,
    ):
        logger.info("chat_run_claim_skipped", run_id=turn.run_id, owner=turn.owner)
        if claimed_at is not None:
            await run_db(ownership._acknowledge_terminal_writer, turn.run_id)
        return False, None
    try:
        await run_db(
            turn.journal.append_operation,
            turn.run_id,
            owner=turn.owner,
            operation_type="worker_started",
            phase="pre_model",
            safety="replayable",
        )
    except run_journal.RunLeaseLost:
        logger.warning("chat_run_worker_fenced_before_start", run_id=turn.run_id, owner=turn.owner)
        return False, None
    return True, claimed_at


def _open_turn(
    turn, *, assistant_chat_seq: Optional[int], raw_user_message: str
) -> asyncio.Event:
    """Start the lease heartbeat and the turn's recorders; returns the lease-lost flag."""
    from core.chat.tool_log import SegmentRecorder
    from core.llm.runtime import workspace

    worker_task = asyncio.current_task()
    if worker_task is None:  # pragma: no cover - asyncio always owns this coroutine
        raise RuntimeError("chat run worker has no asyncio task")
    lease_lost = asyncio.Event()
    turn.lease_task = asyncio.create_task(
        ownership.lease_heartbeat(turn.run_id, turn.owner, worker_task, lease_lost),
        name=f"chat_run_lease:{turn.run_id}",
    )
    # 本轮回答总耗时（extra_data.duration_ms）的起点
    turn.run_started_monotonic = time.monotonic()
    turn.offsets = writer.EventOffsets(
        turn.journal, turn.run_id, turn.owner, lease_lost=lease_lost
    )
    turn.emit = turn.offsets.emit

    # A steer starts a new visible assistant segment in the same backend run.
    # Each segment gets its own message id so persisted history stays in the
    # same chronological order the user saw while streaming.
    turn.current_message_id = turn.message_id
    turn.current_chat_seq = assistant_chat_seq
    turn.latest_user_message = raw_user_message
    workspace.init_state()
    # 正文 / 思考 / 工具卡片的先后，在它们产生的那一刻就记下来，落进
    # metadata.segments；刷新后照着渲染，不做任何反推。
    turn.segments = SegmentRecorder()
    return lease_lost


async def _consume_workflow(turn, workflow) -> bool:
    """Apply every workflow chunk; False once the turn stopped itself (its commit was fenced)."""
    # Close both generators here, on every exit from the loop, before the
    # worker's handlers persist and project the outcome. Otherwise a raise or
    # return out of the loop leaves them to the garbage collector's
    # finaliser, which tears the workflow down later in another task.
    async with contextlib.aclosing(workflow), contextlib.aclosing(
        watchdog._aiter_with_inactivity_timeout(
            workflow,
            run_constants.INACTIVITY_TIMEOUT_SEC,
            is_activity=lambda item: watchdog._is_chat_run_activity(item, turn.chat_id),
            first_response_timeout=run_constants.FIRST_RESPONSE_TIMEOUT_SEC,
        )
    ) as stream:
        async for chunk in stream:
            await _ensure_live(turn)
            async with turn.state_lock:
                await chunks.consume_chunk(turn, chunk)
            if turn.stopped:
                return False
    return True


async def _finish_stream(turn) -> None:
    """Close a workflow that ended normally, unless the run was stopped or paused meanwhile.

    AgentScope may absorb a tool adapter exception after ToolEffectMiddleware
    has already durably paused the run. Re-read the DB before projecting a
    normal terminal marker; otherwise allocate_event_offset correctly
    rejects the non-completed run and the outer handler overwrites
    ``needs_attention`` with ``failed``.
    """
    try:
        current = await run_db(runtime.get_run, turn.run_id)
    except AttributeError:
        # Some narrow unit adapters replace SessionLocal with a commit-only
        # fake that intentionally has no query surface.
        current = None
    if current is not None:
        if current.status == "needs_attention":
            await pauses._pause_for_tool_outcome(
                turn, RuntimeError(current.failure_reason or "tool outcome requires recovery")
            )
            return
        if current.status in run_constants.TERMINAL_STATUSES and current.status != "completed":
            raise asyncio.CancelledError
    # Workflow returned normally (with or without a meta event): write the terminal marker
    await turn.emit({"type": run_constants.TERMINAL_TYPE, "chat_id": turn.chat_id}, terminal=True)


async def _settle_fenced(turn) -> None:
    """The lease is gone. Another process owns recovery now, so this worker must not project
    or persist anything — except when the fencing came from the user's own cancel: nobody
    will take that run over, so the partial answer must be persisted here."""
    logger.warning("chat_run_worker_fenced", run_id=turn.run_id, owner=turn.owner)
    if await run_db(ownership.cancelled_by_user, turn.run_id):
        await run_db(snapshots._persist_cancelled_partial, turn)


async def _settle_cancelled(turn) -> None:
    """The task was cancelled while it held its lease: by the user, or by an external verdict."""
    current = await run_db(runtime.get_run, turn.run_id)
    if current is None or current.status != "cancelled":
        # Reaper/hard-cap/external recovery may cancel the local task
        # after publishing its own authoritative terminal verdict.
        logger.warning(
            "chat_run_worker_stopped_by_external_terminal",
            run_id=turn.run_id,
            status=(current.status if current is not None else None),
        )
        return
    # Triggered by cancel_run: persist what was already produced,
    # then write a user-cancelled event + terminal marker so
    # followers exit gracefully.
    logger.info("chat_run_cancelled", run_id=turn.run_id)
    await run_db(snapshots._persist_cancelled_partial, turn)
    await turn.emit(
        {
            "type": "error",
            "error": "任务已被用户取消",
            "delta": "任务已被用户取消",
            "chat_id": turn.chat_id,
            "_cancelled": True,
        },
        terminal=True,
    )
    await turn.emit(
        {"type": run_constants.TERMINAL_TYPE, "chat_id": turn.chat_id, "_cancelled": True},
        terminal=True,
    )


async def _settle_error(turn, exc: Exception) -> None:
    """Pause a run stopped by a hook or an unknown tool outcome; fail it on anything else."""
    hook_pause = hooks.find_hook_paused(exc)
    unknown = None if hook_pause is not None else errors.find_tool_outcome_unknown(exc)
    if hook_pause is None and unknown is None:
        await failure.fail_turn(turn, exc)
        return
    await snapshots._flush_pending(turn)
    if hook_pause is not None:
        await pauses._pause_for_hook(turn, hook_pause)
    else:
        await pauses._pause_for_tool_outcome(turn, unknown)


async def _deliver_owed_wakes(chat_id: str) -> None:
    """The chat may be free now: a background job that finished meanwhile gets its turn."""
    from core.chat.runtime.job_wakeup import deliver_owed_wakes

    try:
        await deliver_owed_wakes(chat_id)
    except Exception:  # noqa: BLE001 - the ended turn is not affected
        logger.warning("job_wake_delivery_failed", chat_id=chat_id, exc_info=True)


async def _run_workflow(
    *,
    run_id: str,
    chat_id: str,
    user_id: str,
    message_id: str,
    session_messages: List[Dict[str, Any]],
    effective_user_message: str,
    raw_user_message: str,
    context: Dict[str, Any],
    model_name: Optional[str],
    assistant_chat_seq: Optional[int] = None,
    journal_owner: Optional[str] = None,
    recovering: bool = False,
) -> None:
    """Consume astream_chat_workflow, forward chunks to the Redis Stream, persist at the end.

    Every chunk is written to ``jx:chat:run:{run_id}:events`` via ``turn.emit``.
    The first frame is ``run_started`` (run id, message id, start time); the
    rest are the chat stream chunks the frontend already parses.
    """
    turn = TurnState(
        chat_id=chat_id,
        context=context,
        message_id=message_id,
        model_name=model_name,
        run_id=run_id,
        user_id=user_id,
    )
    owned, claimed_at = await _claim_run(turn, journal_owner=journal_owner, recovering=recovering)
    if not owned:
        return
    lease_lost = _open_turn(
        turn, assistant_chat_seq=assistant_chat_seq, raw_user_message=raw_user_message
    )

    # In-flight persistence. The assistant row was created at admission and is
    # refreshed with this turn's display state — right away at tool boundaries,
    # and by the checkpoint task every couple of seconds while text streams —
    # so the server holds the turn at all times, not only at the end. Each
    # refresh is one lease-guarded UPDATE off the event loop carrying only what
    # changed (see inflight_draft); ``turn.state_lock`` keeps the periodic one
    # from capturing a chunk half-applied, and is released while it lands.
    checkpoint_task: Optional[asyncio.Task] = None
    stopped = False
    try:
        await opening.announce_run(turn, claimed_at=claimed_at, recovering=recovering)
        await opening.announce_compaction(turn)
        opening.bind_run_identity(turn)
        checkpoint_task = asyncio.create_task(snapshots._checkpoint_loop(turn))
        workflow = stream_chat_workflow(
            raw_user_message=raw_user_message,
            session_messages=session_messages,
            user_message=effective_user_message,
            context=turn.context,
        )
        if await _consume_workflow(turn, workflow):
            await _finish_stream(turn)
    except asyncio.CancelledError:
        if lease_lost.is_set():
            await _settle_fenced(turn)
        else:
            stopped = True
            await _settle_cancelled(turn)
    except run_journal.RunLeaseLost:
        # A takeover/cancel may race with any journal append.
        await _settle_fenced(turn)
    except Exception as exc:
        await _settle_error(turn, exc)
    finally:
        if checkpoint_task is not None:
            checkpoint_task.cancel()
        # After the terminal state, keep the event stream for the full human
        # wait window plus a recovery grace period so late reconnects can replay.
        await writer.expire_stream(turn.run_id)
        turn.lease_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await turn.lease_task
        await run_db(ownership._acknowledge_terminal_writer, turn.run_id)
        # After a stop the chat is the user's: a finished job waits for the end of the next turn.
        if not stopped:
            spawn(_deliver_owed_wakes(turn.chat_id), name=f"job-wake:{turn.chat_id}")
