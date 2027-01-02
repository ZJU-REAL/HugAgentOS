"""End a turn whose workflow raised: pause it for a person, or fail it with the error."""

from __future__ import annotations

from core.chat.errors import resolve_user_facing_error
from core.chat.service import ChatService
from core.chat.worker.reply import saving
from core.chat.worker.turn_state import TurnState
from core.foundation.db.threads import run_db
from core.foundation.harness.hooks import HookPaused, find_hook_paused
from core.foundation.infra.logging import get_logger
from core.foundation.infra.time import utc_now
from core.runs import constants as run_constants
from core.runs import control
from core.runs.tool_effects.errors import find_tool_outcome_unknown

logger = get_logger(__name__)


async def settle_error(turn: TurnState, exc: Exception) -> None:
    """Pause a run stopped by a hook or an unknown tool outcome; fail it on anything else."""
    hook_pause = find_hook_paused(exc)
    unknown = None if hook_pause is not None else find_tool_outcome_unknown(exc)
    if hook_pause is None and unknown is None:
        await _fail_turn(turn, exc)
        return
    await saving.flush_pending(turn)
    if hook_pause is not None:
        await _pause_for_hook(turn, hook_pause)
    else:
        await pause_for_tool_outcome(turn, unknown)


async def _emit_error(turn: TurnState, text: str) -> None:
    """Close the event log of a run that has ended, telling its followers why."""
    await turn.emit(
        {"type": "error", "error": text, "delta": text, "chat_id": turn.chat_id}, terminal=True
    )
    await turn.emit({"type": run_constants.TERMINAL_TYPE, "chat_id": turn.chat_id}, terminal=True)


async def _pause(turn: TurnState, *, reason: str, cas_lost_event: str, text: str) -> None:
    if not await run_db(turn.journal.needs_attention, turn.run_id, owner=turn.owner, reason=reason):
        current = await run_db(control.get_run, turn.run_id)
        if current is None or current.status != "needs_attention":
            logger.warning(cas_lost_event, run_id=turn.run_id, owner=turn.owner)
            return
    await _emit_error(turn, text)


async def pause_for_tool_outcome(turn: TurnState, exc: BaseException) -> None:
    logger.warning("chat_run_tool_outcome_unknown", run_id=turn.run_id, effect_id=str(exc))
    await _pause(
        turn,
        reason=f"tool outcome pending policy recovery: {exc}",
        cas_lost_event="chat_run_tool_unknown_cas_lost",
        text="工具调用结果无法安全确定，任务已暂停等待处理",
    )


async def _pause_for_hook(turn: TurnState, exc: HookPaused) -> None:
    logger.info("chat_run_hook_paused", run_id=turn.run_id, reason=str(exc))
    await _pause(
        turn,
        reason=f"hook requested pause: {exc}",
        cas_lost_event="chat_run_hook_pause_cas_lost",
        text="任务已按执行策略暂停，等待后续处理",
    )


def _user_facing(exc: Exception) -> str:
    try:
        return resolve_user_facing_error(exc)
    except Exception:
        return "请求处理失败，请稍后重试"


async def _fail_turn(turn: TurnState, exc: Exception) -> None:
    logger.error("chat_run_failed", run_id=turn.run_id, error=str(exc), exc_info=True)
    user_facing = _user_facing(exc)
    failure_text = str(exc)

    def _commit_failed_output(db) -> None:
        # Whatever the turn produced before failing stays in the row, with
        # the error beside it. Runs in the failed-terminal transaction so a
        # fenced worker can never leave a late message behind.
        saving.upsert_assistant(
            ChatService(db),
            turn,
            model_steps=saving.stored_steps(turn),
            error={"error": failure_text, "timestamp": utc_now().isoformat()},
            extra_data=saving.turn_extra(
                turn,
                duration_ms=turn.duration_ms,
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
    await _emit_error(turn, user_facing)
