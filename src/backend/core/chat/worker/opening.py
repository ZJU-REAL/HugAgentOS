"""Open a turn: claim its run, start its lease and event log, and send the first frames."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import Any, Dict, Optional

from core.agent.loop import pinned_files
from core.chat.compaction.service import pop_compaction_notice
from core.chat.compaction.usage_projection import get_chat_context_state
from core.chat.service import ChatService
from core.chat.worker.turn_state import TurnState
from core.foundation.db.threads import run_db, run_in_session
from core.foundation.infra.logging import get_logger
from core.foundation.observability.log_context import set_current_message_id
from core.runs import clock
from core.runs import constants as run_constants
from core.runs import ownership
from core.runs.events import writer
from core.runs.journal.types import RunLeaseLost

logger = get_logger(__name__)


async def claim_run(turn: TurnState, *, recovering: bool) -> tuple[bool, Optional[datetime]]:
    """Take the run's lease: (owned, when this worker marked it running).

    本轮的墙钟起点：认领这一轮的 worker 手里就有它；只有接管别人未完成的
    那一轮时才需要回库里取（见 clock.run_started_at_ms）。
    """
    turn.owner = ownership.new_worker_owner(turn.run_id)
    turn.journal = ownership.journal()
    lease = {"owner": turn.owner, "lease_seconds": run_constants.RUN_LEASE_SECONDS}
    if not recovering:
        claimed_at = await run_db(turn.journal.start, turn.run_id, **lease)
        if claimed_at is None:
            await run_db(ownership.acknowledge_never_started_terminal_writer, turn.run_id)
        return claimed_at is not None, claimed_at

    if not await run_db(turn.journal.claim, turn.run_id, **lease):
        logger.info("chat_run_claim_skipped", run_id=turn.run_id, owner=turn.owner)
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
    except RunLeaseLost:
        logger.warning("chat_run_worker_fenced_before_start", run_id=turn.run_id, owner=turn.owner)
        return False, None
    return True, None


def open_turn(turn: TurnState) -> None:
    """Start the lease heartbeat, the clock and the event log of a claimed run."""
    worker_task = asyncio.current_task()
    if worker_task is None:  # pragma: no cover - asyncio always owns this coroutine
        raise RuntimeError("chat run worker has no asyncio task")
    turn.lease_task = asyncio.create_task(
        ownership.lease_heartbeat(turn.run_id, turn.owner, worker_task, turn.lease_lost),
        name=f"chat_run_lease:{turn.run_id}",
    )
    turn.run_started_monotonic = time.monotonic()
    turn.offsets = writer.EventOffsets(
        turn.journal, turn.run_id, turn.owner, lease_lost=turn.lease_lost
    )
    turn.emit = turn.offsets.emit
    pinned_files.init_state()


async def announce_run(
    turn: TurnState, *, claimed_at: Optional[datetime], recovering: bool
) -> None:
    """Emit ``run_started`` — run id, message id and start time, which the frontend uses to
    resume and cancel — and clear what a recovered run's dead worker had streamed."""
    if recovering:
        await writer.reset_stream_projection(turn.run_id)
    started_at = (
        clock.epoch_ms(claimed_at)
        if claimed_at
        else await run_db(clock.run_started_at_ms, turn.run_id)
    )
    await turn.emit(
        {
            "type": "run_started",
            "run_id": turn.run_id,
            "message_id": turn.message_id,
            "chat_id": turn.chat_id,
            "started_at": started_at,
        }
    )
    if recovering:
        await turn.emit(
            {
                "type": "content_replace",
                "content": "",
                "reason": "run_recovered",
                "chat_id": turn.chat_id,
            }
        )


def _pop_compaction_notice(db, chat_id: str) -> Optional[Dict[str, Any]]:
    """Consume a pending compaction notice; return the state to show, or None."""
    chat_service = ChatService(db)
    if not pop_compaction_notice(chat_service, chat_id):
        return None
    return get_chat_context_state(chat_service, chat_id)["context_compaction"]


async def announce_compaction(turn: TurnState) -> None:
    """Tell the user once that the previous turn's history was compacted in the background.

    Mirrors Codex's post-compaction Warning: the checkpoint was written after the previous
    turn's stream closed. Failures are silent and must never affect the main conversation.
    """
    try:
        state = await run_in_session(_pop_compaction_notice, turn.chat_id)
        if state is not None:
            await turn.emit(
                {
                    "type": "compaction_notice",
                    "chat_id": turn.chat_id,
                    "context_compaction": state,
                }
            )
    except Exception as exc:  # noqa: BLE001
        logger.debug("compaction_notice_failed", chat_id=turn.chat_id, error=str(exc))


def bind_run_identity(turn: TurnState) -> None:
    """Give the workflow and the tool log the join keys of this run.

    The evidence plane joins an episode to its tool sequence on them (GCE ticket 04). Bound
    here rather than at every context construction site: this is the one place that owns both
    the run and its pre-allocated assistant message id.
    """
    turn.context["run_id"] = turn.run_id
    turn.context["message_id"] = turn.message_id
    turn.context["journal_owner"] = turn.owner
    set_current_message_id(turn.message_id)
