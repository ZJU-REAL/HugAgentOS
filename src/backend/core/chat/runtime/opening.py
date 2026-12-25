"""The first frames of a run: when it started, and what a client must reset or know first."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Optional

import core.chat.service as services_ChatService_module
import core.runs.clock as clock
import core.runs.events.writer as writer
from core.db.threads import run_db, run_in_session
from core.infra.logging import get_logger

logger = get_logger(__name__)


def _pop_compaction_notice(db, chat_id: str) -> Optional[Dict[str, Any]]:
    """Consume a pending compaction notice; return the state to show, or None."""
    from core.chat.compaction.service import pop_compaction_notice
    from core.chat.compaction.usage_projection import get_chat_context_state

    chat_service = services_ChatService_module.ChatService(db)
    if not pop_compaction_notice(chat_service, chat_id):
        return None
    return get_chat_context_state(chat_service, chat_id)["context_compaction"]


async def announce_run(turn, *, claimed_at: Optional[datetime], recovering: bool) -> None:
    """Emit ``run_started`` — run id, message id and start time, which the frontend uses to
    resume and cancel — and clear what a recovered run's dead worker had streamed."""
    if recovering:
        await writer._reset_stream_projection(turn.run_id)
    started_at = (
        clock._epoch_ms(claimed_at)
        if claimed_at
        else await run_db(clock._run_started_at_ms, turn.run_id)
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


async def announce_compaction(turn) -> None:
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


def bind_run_identity(turn) -> None:
    """Give the workflow and the tool log the join keys of this run.

    The evidence plane joins an episode to its tool sequence on them (GCE ticket 04). Bound
    here rather than at every context construction site: this is the one place that owns both
    the run and its pre-allocated assistant message id.
    """
    turn.context["run_id"] = turn.run_id
    turn.context["message_id"] = turn.message_id
    turn.context["journal_owner"] = turn.owner
    try:
        from core.harness.log_context import set_current_message_id

        set_current_message_id(turn.message_id)
    except Exception as fallback_error:  # pragma: no cover - logging must never fail a run
        from core.infra.failures import record_best_effort_failure

        record_best_effort_failure("core.chat.runtime.opening:bind_run_identity", fallback_error)
