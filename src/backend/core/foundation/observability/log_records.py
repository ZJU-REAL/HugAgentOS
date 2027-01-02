"""Synchronous writers for tool, sub-agent and skill call logs."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Dict, Iterator, Optional

from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import (
    ChatRun,
    SkillCallLog,
    SubAgentCallLog,
    ToolCallLog,
    ToolEffectLedger,
)
from core.foundation.db.models.chat_runs import subtask_number
from core.foundation.harness import constants as harness_constants
from core.foundation.infra.logging import get_logger
from core.foundation.infra.text.data_masking import mask_sensitive_data
from core.foundation.infra.time import utc_now
from core.foundation.observability import log_context
from core.foundation.observability.result_status import effective_status
from sqlalchemy import select, update
from sqlalchemy.orm import Session

logger = get_logger(__name__)

# Record keys stored as given, under the column of the same name.
_CALL_FIELDS = ("trace_id", "chat_id", "message_id", "user_id")
_TOOL_CALL_FIELDS = (
    *_CALL_FIELDS,
    "tool_display_name",
    "tool_call_id",
    "mcp_server",
    "error_message",
    "duration_ms",
    "subagent_log_id",
    "skill_log_id",
    "sandbox_id",
    "started_at",
)
_SUBAGENT_FIELDS = (
    *_CALL_FIELDS,
    "subagent_id",
    "subagent_type",
    "plan_id",
    "step_id",
    "step_index",
    "step_title",
    "model",
    "parent_subagent_log_id",
)
_SUBAGENT_RESULT_FIELDS = (
    "token_usage",
    "tool_calls_count",
    "skill_calls_count",
    "error_message",
    "duration_ms",
)
_SKILL_CALL_FIELDS = (
    *_CALL_FIELDS,
    "skill_name",
    "skill_version",
    "skill_source",
    "script_name",
    "script_language",
    "exit_code",
    "error_message",
    "duration_ms",
    "started_at",
)


@contextmanager
def _log_write(failed_event: str, **fields: Any) -> Iterator[Session]:
    """Commit the block's rows; a failure is logged as ``failed_event`` and never raised."""
    db: Session = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.warning(failed_event, error=str(exc), **fields)
    finally:
        db.close()


def _pick(record: Dict[str, Any], names: tuple[str, ...]) -> Dict[str, Any]:
    return {name: record.get(name) for name in names}


def _user_name(db: Session, record: Dict[str, Any]) -> Optional[str]:
    return log_context.fetch_username(db, record.get("user_id", ""), record.get("run_id"))


def _ledger_effect(db: Session, record: Dict[str, Any]) -> Optional[tuple[str, str]]:
    """The ``(effect_id, result_id)`` the call was committed under, None outside the ledger."""
    effect_id = str(record.get("effect_id") or "")
    result_id = str(record.get("result_id") or "")
    if effect_id and result_id:  # the dispatcher already named both
        return effect_id, result_id
    intents = db.query(ToolEffectLedger.effect_id, ToolEffectLedger.result_id).filter(
        ToolEffectLedger.event_type == "intent"
    )
    effect = None
    if effect_id:
        effect = intents.filter(ToolEffectLedger.effect_id == effect_id).one_or_none()
    run_id = str(record.get("run_id") or "")
    tool_call_id = str(record.get("tool_call_id") or "")
    if effect is None and run_id and tool_call_id:
        effect = (
            intents.filter(
                ToolEffectLedger.run_id == run_id,
                ToolEffectLedger.tool_call_id == tool_call_id,
            )
            .order_by(ToolEffectLedger.event_id.desc())
            .first()
        )
    return effect


def write_tool_call_sync(record: Dict[str, Any]) -> None:
    if not harness_constants.TOOL_LOG_ENABLED:
        return
    limit = harness_constants.MAX_RESULT_BYTES
    with _log_write("tool_call_log_write_failed", tool=record.get("tool_name")) as db:
        args_safe, _ = log_context.truncate_json(
            log_context.sanitize_tool_args(record.get("tool_args")), limit
        )
        result_safe, result_trunc = log_context.truncate_json(record.get("tool_result"), limit)
        username = _user_name(db, record)
        effect = _ledger_effect(db, record)
        # ToolCallLog stays a replaceable query projection. The pre-allocated
        # result id makes retries update the same row, while ToolEffectLedger
        # remains the append-only recovery authority.
        row_id = (
            (effect[1] if effect is not None else None)
            or record.get("result_id")
            or record.get("id")
            or log_context.new_id()
        )
        row = db.get(ToolCallLog, row_id) or ToolCallLog(id=row_id)
        for name, value in _pick(record, _TOOL_CALL_FIELDS).items():
            setattr(row, name, value)
        row.effect_id = effect[0] if effect is not None else record.get("effect_id")
        row.user_name = username
        row.tool_name = record["tool_name"]
        row.tool_args = args_safe
        row.tool_result = result_safe
        row.result_truncated = bool(result_trunc)
        # A top-level error payload is a failed projection even when an MCP
        # adapter declared the transport call successful.
        row.status = effective_status(record.get("status"), record.get("tool_result"))
        row.source = record.get("source") or "main_agent"
        row.created_at = record.get("created_at") or utc_now()
        db.add(row)


# Agents that are the run itself (a plan's coordinator, a dedicated agent chat), not a sub-task.
RUN_AGENT_TYPES = frozenset({"plan_mode", "user_agent_direct"})


def _reserve_subtask_no(db: Session, record: Dict[str, Any]) -> Optional[str]:
    """Number a sub-agent call under whoever dispatched it, in one atomic UPDATE.

    A sub-agent called by another sub-agent is numbered under that sub-agent; otherwise it is
    numbered under the run. Agents that are the run itself carry the run's own number.
    """
    run_id = record.get("run_id")
    if record.get("subagent_type") in RUN_AGENT_TYPES:
        if not run_id:
            return None
        return db.execute(
            select(ChatRun.task_no).where(ChatRun.run_id == run_id)
        ).scalar_one_or_none()
    row = None
    parent_id = record.get("parent_subagent_log_id")
    if parent_id:
        logs = SubAgentCallLog.__table__
        row = db.execute(
            update(logs)
            .where(logs.c.id == parent_id, logs.c.task_no.is_not(None))
            .values(child_seq=logs.c.child_seq + 1)
            .returning(logs.c.task_no, logs.c.child_seq)
        ).first()
    if row is None and run_id:
        runs = ChatRun.__table__
        row = db.execute(
            update(runs)
            .where(runs.c.run_id == run_id)
            .values(subtask_seq=runs.c.subtask_seq + 1)
            .returning(runs.c.task_no, runs.c.subtask_seq)
        ).first()
    return subtask_number(row[0], row[1]) if row else None


def write_subagent_create_sync(record: Dict[str, Any]) -> None:
    if not harness_constants.SUBAGENT_LOG_ENABLED:
        return
    with _log_write("subagent_log_create_failed", name=record.get("subagent_name")) as db:
        input_safe, _ = log_context.truncate_json(
            record.get("input_messages"), harness_constants.MAX_RESULT_BYTES
        )
        row = SubAgentCallLog(
            **_pick(record, _SUBAGENT_FIELDS),
            id=record["id"],
            user_name=_user_name(db, record),
            subagent_name=record["subagent_name"],
            input_messages=input_safe,
            status="running",
            task_no=_reserve_subtask_no(db, record),
            started_at=record.get("started_at") or utc_now(),
            created_at=utc_now(),
        )
        db.add(row)


def write_subagent_finish_sync(
    subagent_log_id: str,
    status: str,
    updates: Dict[str, Any],
) -> None:
    if not harness_constants.SUBAGENT_LOG_ENABLED:
        return
    limit = harness_constants.MAX_RESULT_BYTES
    with _log_write("subagent_log_finish_failed", id=subagent_log_id) as db:
        row = db.query(SubAgentCallLog).filter(SubAgentCallLog.id == subagent_log_id).one_or_none()
        if row is None:
            return
        row.status = status
        if "output_content" in updates:
            row.output_content, _ = log_context.truncate_log_text(updates["output_content"], limit)
        if "intermediate_steps" in updates:
            row.intermediate_steps, _ = log_context.truncate_json(
                updates["intermediate_steps"], limit
            )
        for name in _SUBAGENT_RESULT_FIELDS:
            if name in updates:
                setattr(row, name, updates[name])
        row.completed_at = utc_now()


def write_skill_call_sync(record: Dict[str, Any]) -> None:
    if not harness_constants.SKILL_LOG_ENABLED:
        return
    limit = harness_constants.MAX_STDOUT_BYTES
    with _log_write("skill_call_log_write_failed", skill=record.get("skill_id")) as db:
        args_safe = mask_sensitive_data(
            record.get("script_args"), field_patterns=harness_constants.REDACT_FIELDS
        )
        args_safe, _ = log_context.truncate_json(args_safe, harness_constants.MAX_RESULT_BYTES)
        stdout_safe, trunc_out = log_context.truncate_log_text(record.get("script_stdout"), limit)
        stderr_safe, trunc_err = log_context.truncate_log_text(record.get("script_stderr"), limit)
        stdin_safe, _ = log_context.truncate_log_text(record.get("script_stdin"), limit)
        row = SkillCallLog(
            **_pick(record, _SKILL_CALL_FIELDS),
            id=record.get("id") or log_context.new_id(),
            user_name=_user_name(db, record),
            skill_id=record["skill_id"],
            invocation_type=record.get("invocation_type") or "auto_load",
            script_args=args_safe,
            script_stdin=stdin_safe,
            script_stdout=stdout_safe,
            script_stderr=stderr_safe,
            output_truncated=bool(trunc_out or trunc_err),
            status=record.get("status") or "success",
            source=record.get("source") or log_context.current_source(),
            subagent_log_id=record.get("subagent_log_id") or log_context.current_subagent_log_id(),
            created_at=record.get("created_at") or utc_now(),
        )
        db.add(row)
