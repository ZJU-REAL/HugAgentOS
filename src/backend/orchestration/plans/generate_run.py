"""Bind Plan generation to run leases and the existing event protocol."""

from __future__ import annotations

import asyncio
import typing as _typing
from contextlib import aclosing
from typing import Any, Dict, List, Optional

import core.chat.service as services_ChatService_module
import core.runs.events.writer as writer  # noqa: F401 - monkeypatched by tests
import core.runs.ownership as ownership  # noqa: F401 - monkeypatched by tests
from core.foundation.infra.logging import get_logger
from core.runs import control  # noqa: F401 - monkeypatched by tests
from orchestration._run_lifecycle import WorkflowRunLifecycle

logger = get_logger(__name__)


async def _run_plan_generate_workflow(
    *,
    run_id: str,
    chat_id: str,
    user_id: str,
    message_id: str,
    task_description: str,
    model_name: str,
    model_provider_id: Optional[str],
    enabled_mcp_ids: Optional[List[str]],
    enabled_skill_ids: Optional[List[str]],
    enabled_kb_ids: Optional[List[str]],
    enabled_agent_ids: Optional[List[str]],
    session_messages: List[Dict[str, Any]],
    uploaded_files: Optional[List[Dict[str, Any]]],
    journal_owner: Optional[str] = None,
) -> None:
    from orchestration.plans.mode import astream_generate_plan

    lifecycle = WorkflowRunLifecycle(
        run_id=run_id,
        chat_id=chat_id,
        message_id=message_id,
        kind="plan_generate",
        log_prefix="plan_generate",
        error_event_type="plan_error",
        journal_owner=journal_owner,
        pending_only=False,
        record_worker_started=True,
        cancel_reason="plan generation worker cancelled",
    )
    if not await lifecycle.claim():
        return

    plan_id_out: _typing.Optional[str] = None
    plan_snapshot: _typing.Optional[_typing.Dict[str, _typing.Any]] = None
    plan_record: _typing.Optional[_typing.Dict[str, _typing.Any]] = None
    assistant_content = ""
    gen_usage: _typing.Optional[_typing.Dict[str, _typing.Any]] = None

    try:
        await lifecycle.emit_started()

        with lifecycle.bind_tool_context():
            async with aclosing(
                astream_generate_plan(
                    task_description=task_description,
                    user_id=user_id,
                    model_name=model_name,
                    model_provider_id=model_provider_id,
                    enabled_mcp_ids=enabled_mcp_ids,
                    enabled_skill_ids=enabled_skill_ids,
                    enabled_kb_ids=enabled_kb_ids,
                    enabled_agent_ids=enabled_agent_ids,
                    session_messages=session_messages,
                    uploaded_files=uploaded_files,
                    chat_id=chat_id,
                )
            ) as events:
                async for event in events:
                    if event.get("type") == "plan_generated":
                        plan_record = dict(event)
                        plan_id_out = event.get("plan_id")
                        plan_title = event.get("title", "")
                        plan_desc = event.get("description", "")
                        steps = event.get("steps", [])
                        step_summary = "\n".join(
                            f"{i + 1}. {s.get('title', '')}" for i, s in enumerate(steps)
                        )
                        assistant_content = (
                            f"已生成执行计划：**{plan_title}**\n\n"
                            f"{plan_desc}\n\n"
                            f"**执行步骤：**\n{step_summary}"
                        )
                        plan_snapshot = {
                            "mode": "preview",
                            "title": plan_title,
                            "description": plan_desc,
                            "steps": [
                                {
                                    "step_order": s.get("step_order", i + 1),
                                    "title": s.get("title", ""),
                                    "description": s.get("description"),
                                    "expected_tools": s.get("expected_tools", []),
                                    "expected_skills": s.get("expected_skills", []),
                                }
                                for i, s in enumerate(steps)
                            ],
                            "total_steps": len(steps),
                            "completed_steps": 0,
                        }
                        gen_usage = event.get("usage") or None
                    await lifecycle.emit(event)

        def _commit_plan_preview(persist_db) -> None:  # noqa: ANN001
            if not assistant_content or not plan_id_out or plan_record is None:
                return
            from core.chat.plans.service import PlanService

            extra_data: _typing.Dict[str, _typing.Any] = {}
            if uploaded_files:
                extra_data["uploaded_files"] = list(uploaded_files)
            agent_name_map = plan_record.get("agent_name_map")
            if isinstance(agent_name_map, dict) and agent_name_map:
                extra_data["agent_name_map"] = dict(agent_name_map)
            PlanService(persist_db).create_plan(
                plan_id=str(plan_id_out),
                user_id=user_id,
                title=str(plan_record.get("title") or "未命名计划"),
                description=str(plan_record.get("description") or ""),
                task_input=task_description,
                steps=list(plan_record.get("steps") or []),
                extra_data=extra_data,
                commit=False,
            )
            services_ChatService_module.ChatService(persist_db).add_message(
                chat_id=chat_id,
                role="assistant",
                content=assistant_content,
                model=model_name,
                message_id=message_id,
                extra_data={
                    "is_markdown": True,
                    "plan_id": plan_id_out,
                    "plan_snapshot": plan_snapshot,
                    "message_id": message_id,
                },
                usage=gen_usage,
                commit=False,
            )

        await lifecycle.complete(
            status="completed",
            usage=gen_usage,
            commit_effect=_commit_plan_preview,
            committed_operation={
                "operation_type": "message_committed",
                "phase": "message_committed",
                "safety": "side_effect_committed",
                "payload": {"message_id": message_id, "plan_id": plan_id_out},
            },
        )
    except asyncio.CancelledError:
        await lifecycle.handle_cancelled(check_already_cancelled=True)
    except Exception as exc:
        await lifecycle.handle_exception(exc)
    finally:
        await lifecycle.close()
