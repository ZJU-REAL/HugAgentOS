"""Recover chat workers from committed snapshots after process loss."""

from __future__ import annotations

from typing import List, Tuple

import core.foundation.db.engine as engine
from core.chat.worker import lifecycle
from core.chat.worker.recovery import saved_answer
from core.chat.worker.recovery.scope_check import validate_recovery_context
from core.chat.worker.turn_state import TurnInput, TurnTarget
from core.foundation.db.models import ChatRun
from core.foundation.db.threads import run_db, run_in_session
from core.foundation.infra.logging import get_logger
from core.runs import control, ownership, tasks
from core.runs.constants import LIVE_STATUSES
from core.runs.events import writer
from core.runs.journal.run_journal import RecoveryDecision
from core.runs.tool_effects.journal import ToolEffectJournal
from core.runs.tool_effects.recovery import recover_incomplete_tool_effects
from sqlalchemy.exc import SQLAlchemyError

logger = get_logger(__name__)

# What the user reads when a run waits for a decision, by the phase it stopped in.
_ATTENTION_TEXT = {
    "model_inflight": "模型调用结果不确定，任务已暂停等待恢复决策",
    "legacy_unrecoverable": "旧版本任务缺少恢复快照，已暂停等待处理",
}
_ATTENTION_DEFAULT_TEXT = "任务在工具结果不确定的安全边界暂停，等待恢复决策"


async def recover_orphan_runs() -> int:
    """Recover claimable runs from their last committed database safe point."""
    recovered = await _stop_orphaned_channel_runs()
    recovered |= await _recover_tool_effects()
    decisions = await run_db(ownership.journal().recover)
    for decision in decisions:
        await _carry_out(decision)
        recovered.add(decision.run_id)
    if recovered:
        logger.info("chat_run_orphan_recovered", count=len(recovered))
    return len(recovered)


def _live_channel_runs(db) -> List[Tuple[str, str]]:
    source = ChatRun.request_payload["source"].as_string()
    return [
        (run_id, chat_id)
        for run_id, chat_id in db.query(ChatRun.run_id, ChatRun.chat_id).filter(
            ChatRun.status.in_(LIVE_STATUSES), source == "desktop_channel"
        )
    ]


async def _stop_orphaned_channel_runs() -> set[str]:
    """Desktop channel runs require a live device lease and a scoped I/O adapter.

    Neither survives process restart. Fail closed before any tool-effect recovery.
    """
    orphans = [
        (run_id, chat_id)
        for run_id, chat_id in await run_in_session(_live_channel_runs)
        if run_id not in tasks.process_state().active_runs
    ]
    for run_id, chat_id in orphans:
        if await run_db(
            ownership.journal().cancel,
            run_id,
            reason="desktop channel lease cannot survive process restart",
        ):
            await writer.write_terminal_to_stream(
                run_id,
                chat_id=chat_id,
                error_text="本机机器人执行已中断，请检查结果后从渠道重新发起",
                cancelled=True,
            )
    return {run_id for run_id, _chat_id in orphans}


async def _recover_tool_effects() -> set[str]:
    """Settle interrupted tool calls; returns the runs that now wait for a decision."""
    decisions = await recover_incomplete_tool_effects(
        journal=ToolEffectJournal(engine.SessionLocal)
    )
    paused = {item.run_id for item in decisions if item.action == "needs_attention"}
    for run_id in paused:
        run = await run_db(control.get_run, run_id)
        if run is not None:
            await writer.write_terminal_to_stream(
                run_id,
                chat_id=run.chat_id or "",
                error_text="工具调用结果无法安全确定，任务已暂停等待处理",
            )
    return paused


async def _carry_out(decision: RecoveryDecision) -> None:
    """Resume, commit or announce one run as the journal decided."""
    chat_id = decision.chat_id or ""
    text = None
    if decision.action == "resume":
        restored = await run_db(_restore_recovered_chat, decision)
        if not _register_recovered_chat(decision, restored) and await run_db(
            ownership.journal().needs_attention,
            decision.run_id,
            reason="run kind or recovery snapshot cannot be resumed automatically",
        ):
            text = "任务缺少可恢复快照，已暂停等待处理"
    elif decision.action == "resume_from_snapshot":
        if await saved_answer.commit_recovered_chat_snapshot(decision) is False:
            text = "已保存的模型结果无法安全提交，任务已暂停等待处理"
    elif decision.action == "needs_attention":
        text = _ATTENTION_TEXT.get(decision.phase, _ATTENTION_DEFAULT_TEXT)
    elif decision.action == "completed":
        await saved_answer.write_recovered_terminal_marker(decision.run_id, chat_id=chat_id)
    elif decision.action == "failed":
        text = "服务重启发生在任务准备完成前，请重新发起"
    if text is not None:
        await writer.write_terminal_to_stream(decision.run_id, chat_id=chat_id, error_text=text)


def _restore_recovered_chat(decision: RecoveryDecision):
    """Load and validate what a resumed worker needs; ``None`` when it cannot resume.

    Database work only, so the recovery loop runs it in a worker thread.
    """
    snapshot = dict(decision.snapshot or {})
    if snapshot.get("kind") != "chat":
        return None
    args = snapshot.get("worker_args")
    if not isinstance(args, dict):
        return None
    required = {
        "session_messages",
        "effective_user_message",
        "raw_user_message",
        "context",
    }
    if not required.issubset(args):
        return None
    recovered_run = control.get_run(decision.run_id)
    if recovered_run and (recovered_run.request_payload or {}).get("source") == "desktop_channel":
        return None
    try:
        with engine.SessionLocal() as db:
            restored_context = validate_recovery_context(
                db,
                recovered_run,
                args.get("context"),
                user_id=decision.user_id,
                chat_id=decision.chat_id,
            )
            if "context" in snapshot:
                validate_recovery_context(
                    db,
                    recovered_run,
                    snapshot["context"],
                    user_id=decision.user_id,
                    chat_id=decision.chat_id,
                )
    except (ValueError, SQLAlchemyError):
        logger.warning("chat_run_recovery_scope_rejected", run_id=decision.run_id)
        return None
    return recovered_run, restored_context


def _register_recovered_chat(decision: RecoveryDecision, restored) -> bool:
    """Start the worker for a run :func:`_restore_recovered_chat` validated."""
    if restored is None:
        return False
    recovered_run, restored_context = restored
    seq = recovered_run.assistant_chat_seq if recovered_run is not None else None
    lifecycle.start(
        TurnTarget(
            run_id=decision.run_id,
            chat_id=decision.chat_id,
            user_id=decision.user_id,
            message_id=decision.message_id,
            assistant_chat_seq=int(seq) if seq is not None else None,
        ),
        TurnInput.stored(decision.snapshot["worker_args"], context=restored_context),
        name="chat_run_recovery",
        recovering=True,
    )
    return True
