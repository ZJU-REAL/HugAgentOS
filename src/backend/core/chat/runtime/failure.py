"""Commit a failed turn: what it had produced stays in the chat, with the error beside it."""

from __future__ import annotations

import time

import core.chat.service as services_ChatService_module
import core.runs.clock as clock
from core.chat.runtime import snapshots
from core.db.threads import run_db
from core.infra.logging import get_logger
from core.runs import constants as run_constants

logger = get_logger(__name__)


def _user_facing(exc: Exception) -> str:
    from core.chat.context import resolve_user_facing_error

    try:
        return resolve_user_facing_error(exc)
    except Exception:
        return "请求处理失败，请稍后重试"


async def fail_turn(turn, exc: Exception) -> None:
    logger.error("chat_run_failed", run_id=turn.run_id, error=str(exc), exc_info=True)
    user_facing = _user_facing(exc)
    failure_text = str(exc)

    def _commit_failed_output(db) -> None:
        # Whatever the turn produced before failing stays in the row, with
        # the error beside it. Runs in the failed-terminal transaction so a
        # fenced worker can never leave a late message behind.
        snapshots._upsert_assistant(
            services_ChatService_module.ChatService(db),
            turn,
            model_steps=snapshots._model_steps_payload(turn),
            error={"error": failure_text, "timestamp": clock._utcnow().isoformat()},
            extra_data=snapshots._turn_extra(
                turn,
                duration_ms=int((time.monotonic() - turn.run_started_monotonic) * 1000),
                segments=turn.segments.payload(),
            ),
        )

    failed = await run_db(
        turn.journal.complete,
        turn.run_id,
        owner=turn.owner,
        status="failed",
        failure_reason=failure_text[:1000],
        last_event_offset=turn.offsets.last,
        commit_effect=_commit_failed_output,
    )
    if not failed:
        logger.warning("chat_run_failure_cas_lost", run_id=turn.run_id, owner=turn.owner)
        return
    await turn.emit(
        {
            "type": "error",
            "error": user_facing,
            "delta": user_facing,
            "chat_id": turn.chat_id,
        },
        terminal=True,
    )
    await turn.emit({"type": run_constants.TERMINAL_TYPE, "chat_id": turn.chat_id}, terminal=True)
