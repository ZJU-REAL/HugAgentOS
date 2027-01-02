"""End a turn that was stopped from outside: by the user, or by a worker that took it over."""

from __future__ import annotations

import core.foundation.db.engine as engine
from core.agent.loop import pinned_files
from core.chat.service import ChatService
from core.chat.worker.reply import saving
from core.chat.worker.turn_state import TurnState
from core.foundation.db.threads import run_db
from core.foundation.infra.logging import get_logger
from core.runs import constants as run_constants
from core.runs import control, ownership
from core.workspace.files.artifacts.service import persist_artifacts
from core.workspace.projects.edition import project_scope_from_context

logger = get_logger(__name__)


async def settle_fenced(turn: TurnState) -> None:
    """The lease is gone. Another process owns recovery now, so this worker must not project
    or persist anything — except when the fencing came from the user's own cancel: nobody
    will take that run over, so the partial answer must be persisted here."""
    logger.warning("chat_run_worker_fenced", run_id=turn.run_id, owner=turn.owner)
    if await run_db(ownership.cancelled_by_user, turn.run_id):
        await run_db(persist_partial_answer, turn)


async def settle_cancelled(turn: TurnState) -> None:
    """The task was cancelled while it held its lease: by the user, or by an external verdict."""
    current = await run_db(control.get_run, turn.run_id)
    if current is None or current.status != "cancelled":
        # Reaper/hard-cap/external recovery may cancel the local task
        # after publishing its own authoritative terminal verdict.
        logger.warning(
            "chat_run_worker_stopped_by_external_terminal",
            run_id=turn.run_id,
            status=(current.status if current is not None else None),
        )
        return
    logger.info("chat_run_cancelled", run_id=turn.run_id)
    await run_db(persist_partial_answer, turn)
    text = "任务已被用户取消"
    for event in (
        {"type": "error", "error": text, "delta": text},
        {"type": run_constants.TERMINAL_TYPE},
    ):
        await turn.emit({**event, "chat_id": turn.chat_id, "_cancelled": True}, terminal=True)


def persist_partial_answer(turn: TurnState) -> None:
    try:
        _commit_partial_answer(turn)
    except Exception:  # noqa: BLE001 - 落库失败不能吞掉取消收尾
        logger.warning(
            "chat_run_cancelled_partial_persist_failed",
            run_id=turn.run_id,
            exc_info=True,
        )


def _commit_partial_answer(turn: TurnState) -> None:
    """把用户按下停止那一刻已产出的正文与工具卡片落库。

    cancel_run 先写终态并清租约，之后 journal.complete 的 CAS 必然失败，
    worker 再也借不到 commit_effect 提交本轮输出 —— 所以这里直接写库。
    message_id 固定，用 upsert 保证重复取消 / 恢复不会留下两条。
    """
    saving.flush_thinking(turn)
    if not turn.has_output:
        return
    # 停下来时还没回结果的工具：不标记的话前端按"缺 status 即成功"渲染，
    # 刷新后一张没跑完的卡片会显示成执行成功。模型侧的记录由 stored_steps
    # 配平：悬空的调用补一条结局未知的结果，下一轮模型看到的是事实而不是半步。
    for card in turn.tool_calls_log:
        if "result" not in card and not card.get("status"):
            card["status"] = "interrupted"
    pinned = pinned_files.get_pinned()
    extra = saving.turn_extra(
        turn,
        is_markdown=saving.shows_markdown(turn.full_response),
        cancelled=True,
        artifacts=pinned,
        workspace_files=pinned_files.get_pinned_file_ids(),
        duration_ms=turn.duration_ms,
        segments=turn.segments.payload(),
        **saving.model_facts(turn),
    )
    with engine.SessionLocal() as db:
        saving.upsert_assistant(
            ChatService(db), turn, model_steps=saving.stored_steps(turn), extra_data=extra
        )
        persist_artifacts(
            db,
            turn.user_id,
            turn.chat_id,
            pinned,
            scope=project_scope_from_context(turn.context),
            commit=False,
        )
        db.commit()
