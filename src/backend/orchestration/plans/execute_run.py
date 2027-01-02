"""Bind Plan execution to run leases, event replay and terminal persistence."""

from __future__ import annotations

import asyncio
import typing as _typing
from contextlib import aclosing
from typing import Any, Dict, List, Optional

import core.chat.service as services_ChatService_module
import core.foundation.db.engine as engine
import core.foundation.db.models as models
import core.runs.events.writer as writer  # noqa: F401 - monkeypatched by tests
import core.runs.ownership as ownership  # noqa: F401 - monkeypatched by tests
from core.foundation.db.threads import run_in_session
from core.foundation.infra.logging import get_logger
from orchestration._run_lifecycle import WorkflowRunLifecycle

logger = get_logger(__name__)


def _is_automation_chat(db, chat_id: str) -> bool:
    session = db.get(models.ChatSession, chat_id)
    return bool(session and (session.extra_data or {}).get("automation_run"))


def _execution_snapshot(db, plan_id, user_id, completed_steps, total_steps, result_text):
    from core.chat.plans.service import PlanService

    plan = PlanService(db).get_plan(plan_id, user_id)
    if not plan:
        return None
    return PlanService.build_execution_snapshot(
        plan, completed_steps=completed_steps, total_steps=total_steps, result_text=result_text
    )


async def _run_plan_execute_workflow(
    *,
    run_id: str,
    plan_id: str,
    chat_id: str,
    user_id: str,
    message_id: str,
    enabled_mcp_ids: Optional[List[str]],
    enabled_skill_ids: Optional[List[str]],
    enabled_kb_ids: Optional[List[str]],
    enabled_agent_ids: Optional[List[str]],
    session_messages: List[Dict[str, Any]],
    model_name: str,
    journal_owner: Optional[str] = None,
) -> None:
    """Background plan-execute worker. Streams via XADD, persists at end."""
    from core.agent.loop import pinned_files as _workspace_mod
    from core.chat.messages.tool_log import attach_tool_result as _attach_tool_result
    from core.chat.messages.tool_log import upsert_tool_call as _upsert_tool_call
    from core.workspace.files.artifacts.service import persist_artifacts as _persist_artifacts
    from orchestration.plans.execution import astream_execute_plan

    lifecycle = WorkflowRunLifecycle(
        run_id=run_id,
        chat_id=chat_id,
        message_id=message_id,
        kind="plan_execute",
        log_prefix="plan_run",
        error_event_type="plan_error",
        error_extra={"plan_id": plan_id},
        journal_owner=journal_owner,
        cancel_reason="plan worker cancelled",
    )
    if not await lifecycle.claim():
        return

    result_text = ""
    completed_steps = 0
    total_steps = 0
    exec_usage: _typing.Optional[_typing.Dict[str, _typing.Any]] = None
    tool_calls_log: _typing.List[_typing.Dict[str, _typing.Any]] = []
    _workspace_mod.init_state()

    plan_snapshot = None
    _ws_pinned: List[Any] = []
    artifacts_meta: List[Any] = []
    _ws_files: List[Any] = []

    def _commit_plan_result(persist_db) -> None:  # noqa: ANN001
        chat_service = services_ChatService_module.ChatService(persist_db)
        _cancelled = bool((plan_snapshot or {}).get("cancelled"))
        content = result_text or (
            f"计划执行已中断：共 {total_steps} 步，完成 {completed_steps} 步。"
            if _cancelled
            else f"计划执行完成：共 {total_steps} 步，完成 {completed_steps} 步。"
        )
        chat_service.add_message(
            chat_id=chat_id,
            role="assistant",
            content=content,
            model=model_name,
            message_id=message_id,
            extra_data={
                "is_markdown": bool(result_text),
                "plan_id": plan_id,
                "completed_steps": completed_steps,
                "total_steps": total_steps,
                "plan_snapshot": plan_snapshot,
                "artifacts": artifacts_meta,
                "workspace_files": _ws_files,
                "message_id": message_id,
            },
            tool_calls=tool_calls_log or None,
            usage=exec_usage,
            commit=False,
        )
        from core.workspace.projects.edition import project_scope_from_chat_id

        _persist_artifacts(
            persist_db,
            user_id,
            chat_id,
            _ws_pinned,
            scope=project_scope_from_chat_id(persist_db, chat_id),
            commit=False,
        )

    def _persist_plan_partial() -> None:
        nonlocal plan_snapshot, artifacts_meta, _ws_pinned, _ws_files
        plan_snapshot = dict(plan_snapshot or {})
        plan_snapshot["cancelled"] = True
        _ws_pinned = _workspace_mod.get_pinned()
        artifacts_meta = _ws_pinned
        _ws_files = _workspace_mod.get_pinned_file_ids()
        try:
            with engine.SessionLocal() as _db:
                if _db.get(models.ChatMessage, message_id) is not None:
                    return
                _commit_plan_result(_db)
                _db.commit()
        except Exception:  # noqa: BLE001
            logger.warning(
                "plan_run_cancelled_partial_persist_failed", run_id=run_id, exc_info=True
            )

    try:
        await lifecycle.emit_started(plan_id=plan_id)

        with lifecycle.bind_tool_context():
            automation_run = await run_in_session(_is_automation_chat, chat_id)
            async with aclosing(
                astream_execute_plan(
                    plan_id=plan_id,
                    user_id=user_id,
                    model_name=model_name,
                    enabled_mcp_ids=enabled_mcp_ids,
                    enabled_skill_ids=enabled_skill_ids,
                    enabled_kb_ids=enabled_kb_ids,
                    enabled_agent_ids=enabled_agent_ids,
                    session_messages=session_messages,
                    chat_id=chat_id,
                    run_id=run_id,
                    automation_run=automation_run,
                )
            ) as events:
                async for event in events:
                    evt_type = event.get("type")
                    if evt_type == "plan_complete":
                        result_text = event.get("result_text", "")
                        completed_steps = event.get("completed_steps", 0)
                        total_steps = event.get("total_steps", 0)
                        exec_usage = event.get("usage") or None
                    elif evt_type == "tool_call":
                        _upsert_tool_call(
                            tool_calls_log,
                            {
                                "tool_name": event.get("tool_name"),
                                "tool_id": event.get("tool_id"),
                                "tool_args": event.get("tool_args", {}),
                                "step_id": event.get("step_id"),
                            },
                        )
                    elif evt_type == "tool_result":
                        _attach_tool_result(
                            tool_calls_log,
                            event.get("tool_id"),
                            event.get("tool_name"),
                            event.get("result"),
                        )
                    await lifecycle.emit(event)

        try:
            plan_snapshot = await run_in_session(
                _execution_snapshot, plan_id, user_id, completed_steps, total_steps, result_text
            )
        except Exception as snap_exc:
            logger.warning("plan_run_snapshot_failed", run_id=run_id, error=str(snap_exc))

        _ws_pinned = _workspace_mod.get_pinned()
        artifacts_meta = _ws_pinned
        _ws_files = _workspace_mod.get_pinned_file_ids()

        await lifecycle.complete(
            status="completed",
            usage=exec_usage,
            commit_effect=_commit_plan_result,
            committed_operation={
                "operation_type": "message_committed",
                "phase": "message_committed",
                "safety": "side_effect_committed",
                "payload": {"message_id": message_id},
            },
            on_cas_lost_if_cancelled=_persist_plan_partial,
        )
    except asyncio.CancelledError:
        await lifecycle.handle_cancelled(on_fenced_cancelled=_persist_plan_partial)
    except Exception as exc:
        await lifecycle.handle_exception(exc)
    finally:
        await lifecycle.close()
