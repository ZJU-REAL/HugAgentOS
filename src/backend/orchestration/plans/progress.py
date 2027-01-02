"""A running plan's state, and the one place each plan and step outcome is recorded."""

from __future__ import annotations

import time as _time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.chat.plans.service import PlanService
from core.foundation.db.threads import run_db, run_in_session
from core.foundation.infra.time import utc_now
from core.foundation.observability import log_writer
from core.runs.control import is_run_cancelled
from orchestration.plans.mode import _load_visible_agents, _resolve_plugin_capabilities
from orchestration.plans.step_prompt import extract_summary
from sqlalchemy.orm import Session

_PER_STEP_OUTPUT_CHARS = 3000
_MAX_PREVIOUS_OUTPUTS = 6


def plan_snapshot(db: Session, plan_id: str, user_id: str):
    plan = PlanService(db).get_plan(plan_id, user_id)
    if plan is None:
        return None
    list(plan.steps)
    db.expunge_all()
    return plan


def start_execution(
    db: Session,
    plan_id: str,
    user_id: str,
    chat_id: Optional[str],
    enabled_skill_ids: Optional[List[str]],
    enabled_mcp_ids: Optional[List[str]],
):
    from core.workspace.projects.edition import build_project_ctx_from_chat_id

    project_ctx = build_project_ctx_from_chat_id(db, chat_id)
    skills, mcps, _plugins = _resolve_plugin_capabilities(
        db, user_id, enabled_skill_ids, enabled_mcp_ids
    )
    PlanService(db).update_plan(plan_id, status="running")
    return project_ctx, skills, mcps


def _plan_status(db: Session, plan_id: str) -> Optional[str]:
    from core.foundation.db.models import Plan

    return db.query(Plan.status).filter(Plan.plan_id == plan_id).scalar()


def update_step(db: Session, step_id: str, **changes: Any) -> None:
    PlanService(db).update_step(step_id, **changes)


def update_plan(db: Session, plan_id: str, **changes: Any) -> None:
    PlanService(db).update_plan(plan_id, **changes)


def step_inputs(
    db: Session,
    user_id: str,
    task: str,
    agent_ids: Optional[List[str]],
    cached_agents: Optional[List[Dict[str, Any]]],
):
    from core.ontology.enforcement.runtime_policy import build_user_ontology_runtime

    agents = (
        cached_agents if cached_agents is not None else _load_visible_agents(db, user_id, agent_ids)
    )
    _enabled, runtime = build_user_ontology_runtime(user_id=user_id, task=task, db=db)
    return agents, runtime


@dataclass
class PlanRun:
    """One execution of a plan: its fixed inputs and what its finished steps left behind."""

    plan: Any
    plan_id: str
    user_id: str
    chat_id: Optional[str]
    run_id: Optional[str]
    model_name: str
    automation_run: bool
    uploaded_files: List[Dict[str, Any]]
    enabled_mcp_ids: Optional[List[str]]
    enabled_skill_ids: Optional[List[str]]
    enabled_kb_ids: Optional[List[str]]
    enabled_agent_ids: Optional[List[str]]
    project_ctx: Any = None
    history: List[Dict[str, Any]] = field(default_factory=list)
    log_id: str = ""
    started: float = field(default_factory=_time.monotonic)

    completed: int = 0
    cancelled: bool = False
    tool_count: int = 0
    last_text: str = ""
    summaries: List[str] = field(default_factory=list)
    outputs: List[str] = field(default_factory=list)  # the latest steps' texts, for the next prompt
    mcp_clients: List[Any] = field(default_factory=list)  # every step's, closed with the plan
    agents_by_ids: Dict[Optional[tuple], List[Dict[str, Any]]] = field(default_factory=dict)

    async def cancellation_requested(self) -> bool:
        if not self.run_id:
            return False
        try:
            return await run_db(is_run_cancelled, self.run_id)
        except Exception:
            return False

    async def should_stop(self) -> bool:
        return (
            self.cancelled
            or await run_in_session(_plan_status, self.plan_id) == "cancelled"
            or await self.cancellation_requested()
        )

    def remember_output(self, step: Any, text: str) -> None:
        if not text:
            return
        self.last_text = text
        if len(text) > _PER_STEP_OUTPUT_CHARS:
            text = text[:_PER_STEP_OUTPUT_CHARS] + "\n…（输出过长已截断）"
        self.outputs = (self.outputs + [f"### 步骤{step.step_order}：{step.title}\n{text}"])[
            -_MAX_PREVIOUS_OUTPUTS:
        ]


@dataclass
class StepRun:
    """One step while it runs, and the one place its outcome is recorded."""

    run: PlanRun
    step: Any
    instruction: str
    log_id: str
    started: float
    text: str = ""
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    ontology_runtime: Dict[str, Any] = field(default_factory=dict)

    def _complete_event(self, status: str, summary: str) -> Dict[str, Any]:
        return {
            "type": "plan_step_complete",
            "step_id": self.step.step_id,
            "status": status,
            "summary": summary,
        }

    async def _finish_log(self, status: str, **details: Any) -> None:
        await log_writer.finish_subagent_log(
            self.log_id,
            status=status,
            output_content=self.text,
            duration_ms=int((_time.monotonic() - self.started) * 1000),
            **details,
        )

    async def cancel(self) -> Dict[str, Any]:
        self.text = "步骤执行被取消"
        await run_in_session(
            update_step, self.step.step_id, status="skipped", completed_at=utc_now()
        )
        await self._finish_log("cancelled")
        return self._complete_event("cancelled", "已取消")

    async def succeed(self) -> Dict[str, Any]:
        run, step = self.run, self.step
        run.remember_output(step, self.text)
        summary = extract_summary(self.text, max_len=200)
        run.summaries.append(f"步骤{step.step_order}({step.title}): {summary}")
        await run_in_session(
            update_step,
            step.step_id,
            status="success",
            result_summary=summary,
            ai_output=self.text[:5000],
            tool_calls_log=self.tool_calls,
            completed_at=utc_now(),
        )
        run.completed += 1
        await self._finish_log(
            "success",
            intermediate_steps=self.tool_calls[:100] if self.tool_calls else None,
            tool_calls_count=len(self.tool_calls),
            error_message=None,
        )
        run.tool_count += len(self.tool_calls)
        return self._complete_event("success", summary)

    async def fail(self, error: str) -> List[Dict[str, Any]]:
        step = self.step
        await run_in_session(
            update_step, step.step_id, status="failed", error_message=error, completed_at=utc_now()
        )
        await self._finish_log("failed", error_message=error, tool_calls_count=len(self.tool_calls))
        self.run.summaries.append(f"步骤{step.step_order}({step.title}): 失败 - {error}")
        return [
            self._complete_event("failed", f"执行失败: {error}"),
            {
                "type": "plan_error",
                "plan_id": self.run.plan_id,
                "step_id": step.step_id,
                "error": error,
            },
        ]
