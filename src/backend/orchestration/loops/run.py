"""Bind autonomous Loop execution to leases and transactional checkpoints."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import core.chat.service as services_ChatService_module
import core.foundation.db.engine as engine
import core.runs.events.writer as writer
import core.runs.journal.run_journal as run_journal
import core.runs.ownership as ownership  # noqa: F401 - monkeypatched by tests
from core.foundation.db.threads import run_db, run_in_session
from core.foundation.infra.logging import get_logger
from core.runs import control
from orchestration._run_lifecycle import WorkflowRunLifecycle
from orchestration.loops.constants import LOOP_STATUS_ZH
from orchestration.loops.presentation import _loop_transcript_md, record_loop_event

logger = get_logger(__name__)

# The run status a finished loop's own status maps to; anything else failed.
_RUN_STATUS = {
    "completed": "completed",
    "budget_exhausted": "completed",
    "awaiting_human": "completed",
    "cancelled": "cancelled",
}


def _project_binding(db, project_id, chat_id):
    """The project context, and whether the loop's chat still needs binding to it."""
    from core.foundation.db.models import ChatSession
    from core.workspace.projects.edition import build_project_ctx

    project_ctx = build_project_ctx(db, project_id)
    if not project_ctx:
        return project_ctx, False
    sess = db.get(ChatSession, chat_id)
    return project_ctx, sess is not None and sess.project_id != project_id


class _LoopRunStore:
    """What one loop run writes while it works: its message, ledger, steering and binding.

    Every write is a journal operation fenced by the run's lease, except the
    partial message kept after the lease is already gone.
    """

    def __init__(self, lifecycle: WorkflowRunLifecycle, *, loop_id: str, chat_id: str, message_id: str) -> None:
        from features.automation.loops import LoopService

        self._loops = LoopService
        self._lifecycle = lifecycle
        self._run_id = lifecycle.run_id
        self.loop_id = loop_id
        self.chat_id = chat_id
        self.message_id = message_id
        self._content: List[str] = []
        self._tools: List[Dict[str, Any]] = []
        self._tool_index: Dict[str, int] = {}

    def _operation(self, operation_type: str, phase: str, commit_effect, **payload: Any) -> None:
        self._lifecycle.journal.append_operation(
            self._run_id,
            owner=self._lifecycle.owner,
            operation_type=operation_type,
            phase=phase,
            safety="side_effect_committed",
            payload={"loop_id": self.loop_id, **payload},
            commit_effect=commit_effect,
        )

    # ── The loop's message, growing with its events ──────────────────────────

    async def emit(self, event: Dict[str, Any], *, terminal: bool = False) -> None:
        offsets = self._lifecycle.offsets
        await offsets.take(terminal=terminal)
        record_loop_event(event, self._content, self._tools, self._tool_index)
        await writer.xadd_event(self._run_id, offsets.last, event)
        if event.get("type") in ("requirement_passed", "iteration_evaluated"):
            await run_db(self._flush_message)

    def _body(self) -> str:
        return "".join(self._content).strip()

    def _message_effect(self, status: str):
        body, tools = self._body(), [dict(item) for item in self._tools]
        if not body and not tools:
            return None
        return lambda db: self._upsert_message(db, body, tools, status)

    def _upsert_message(self, db, content: str, tools, status: str, **fields: Any) -> None:
        services_ChatService_module.ChatService(db).upsert_message(
            chat_id=self.chat_id,
            role="assistant",
            content=content,
            message_id=self.message_id,
            tool_calls=tools or None,
            extra_data={"autonomous_loop": True, "loop_id": self.loop_id, "loop_status": status},
            commit=False,
            **fields,
        )

    def _flush_message(self) -> None:
        effect = self._message_effect("running")
        if effect is None:
            return
        try:
            self._operation("loop_checkpoint_committed", "loop_checkpoint", effect, message_id=self.message_id)
        except run_journal.RunLeaseLost:
            raise
        except Exception:  # noqa: BLE001
            logger.warning("loop incremental persist failed", exc_info=True)

    def partial_effect(self, status: str):
        """The message so far as a terminal commit's effect, with the operation describing it."""
        effect = self._message_effect(status)
        if effect is None:
            return None, None
        return effect, self._message_operation("loop_partial_message_committed")

    def persist_partial(self) -> None:
        effect = self._message_effect("cancelled")
        if effect is None:
            return
        try:
            with engine.SessionLocal() as db:
                effect(db)
                db.commit()
        except Exception:  # noqa: BLE001
            logger.warning(
                "autonomous_loop_cancelled_partial_persist_failed", run_id=self._run_id, exc_info=True
            )

    def _message_operation(self, name: str) -> Dict[str, Any]:
        return {
            "operation_type": name,
            "phase": name,
            "safety": "side_effect_committed",
            "payload": {"loop_id": self.loop_id, "message_id": self.message_id},
        }

    # ── Checkpoints the driver asks for ──────────────────────────────────────

    def load_ledger(self) -> Optional[Dict[str, Any]]:
        try:
            with engine.SessionLocal() as db:
                return self._loops(db).load_ledger(self.loop_id)
        except Exception:  # noqa: BLE001
            logger.warning("loop load_ledger failed", exc_info=True)
            return None

    def save_ledger(self, ledger: Dict[str, Any]) -> None:
        self._operation(
            "loop_ledger_committed", "loop_checkpoint",
            lambda db: self._loops(db).save_ledger(self.loop_id, ledger, commit=False),
        )

    def poll_steering(self) -> List[str]:
        try:
            found: List[str] = []
            self._operation(
                "loop_steering_polled", "loop_checkpoint",
                lambda db: found.extend(self._loops(db).consume_steering(self.loop_id, commit=False)),
            )
            return found
        except run_journal.RunLeaseLost:
            raise
        except Exception:  # noqa: BLE001
            logger.warning("loop consume_steering failed", exc_info=True)
            return []

    # ── Start and result ─────────────────────────────────────────────────────

    async def bind_project(self, project_id: str) -> Optional[Dict[str, Any]]:
        """The project's context, after binding the loop's chat to it if it was not."""
        from core.foundation.db.models import ChatSession

        def _bind(db) -> None:  # noqa: ANN001
            session = db.get(ChatSession, self.chat_id)
            if session is not None:
                session.project_id = project_id

        try:
            project_ctx, needs_binding = await run_in_session(_project_binding, project_id, self.chat_id)
            if project_ctx and needs_binding:
                await run_db(self._operation, "loop_project_bound", "pre_model", _bind, project_id=project_id)
            return project_ctx
        except run_journal.RunLeaseLost:
            raise
        except Exception:  # noqa: BLE001
            logger.warning("loop project_ctx resolve failed", exc_info=True)
            return None

    def commit_start(self, *, objective: str, is_resume: bool, session_id: str) -> None:
        def _commit(db) -> None:  # noqa: ANN001
            if objective and not is_resume:
                services_ChatService_module.ChatService(db).add_message(
                    chat_id=self.chat_id,
                    role="user",
                    content=objective,
                    message_id=f"{self.message_id}_objective",
                    extra_data={"autonomous_loop": True, "loop_id": self.loop_id},
                    commit=False,
                )
            self._loops(db).mark_running(self.loop_id, workspace_session=session_id, commit=False)

        self._operation("loop_started_committed", "pre_model", _commit)

    async def complete(self, objective: str, result: Any) -> None:
        body = self._body()
        if body:
            content = (
                f"{body}\n\n---\n**{LOOP_STATUS_ZH.get(result.status, result.status)}** · 共 {result.iterations} 轮"
                + (f" · 最终分 {result.final_score}" if result.final_score is not None else "")
            )
        else:
            content = _loop_transcript_md(objective, result)
        usage = {"total_tokens": result.tokens_spent}

        def _commit(db) -> None:  # noqa: ANN001
            self._loops(db).persist_result(self.loop_id, result, commit=False)
            self._upsert_message(db, content, self._tools, result.status, usage=usage)

        await self._lifecycle.complete(
            status=_RUN_STATUS.get(result.status, "failed"),
            usage=usage,
            commit_effect=_commit,
            committed_operation=self._message_operation("loop_result_committed"),
        )


async def _run_autonomous_loop_workflow(
    *,
    run_id: str,
    loop_id: str,
    chat_id: str,
    user_id: str,
    message_id: str,
    goal_spec: Dict[str, Any],
    budget: Dict[str, Any],
    model_name: Optional[str],
    model_provider_id: Optional[str] = None,
    evaluator_model: Optional[str] = None,
    worker_max_iters: int = 15,
    hitl_enabled: bool = False,
    enable_thinking: bool = False,
    chat_mode: Optional[str] = None,
    is_resume: bool = False,
    project_id: Optional[str] = None,
    automation_run: bool = False,
    journal_owner: Optional[str] = None,
) -> None:
    from core.foundation.auth.tenancy import tenant_of
    from orchestration.loops.driver import LoopBudget, run_autonomous_loop
    from orchestration.loops.requirements import GoalSpec

    lifecycle = WorkflowRunLifecycle(
        run_id=run_id,
        chat_id=chat_id,
        message_id=message_id,
        kind="autonomous_loop",
        log_prefix="autonomous_loop",
        error_event_type="loop_error",
        journal_owner=journal_owner,
        cancel_reason="autonomous loop worker cancelled",
        error_max_len=500,
    )
    if not await lifecycle.claim():
        return

    store = _LoopRunStore(lifecycle, loop_id=loop_id, chat_id=chat_id, message_id=message_id)
    lifecycle.set_emitter(store.emit)
    goal = GoalSpec(
        objective=goal_spec.get("objective", ""),
        acceptance_criteria=goal_spec.get("acceptance_criteria", []) or [],
    )
    limits = LoopBudget(
        max_iters=int(budget.get("max_iters", 0) or 0),
        max_wall_clock_s=float(budget.get("max_wall_clock_s", 0) or 0),
        max_tokens=int(budget.get("max_tokens", 0) or 0),
    )
    try:
        project_ctx = await store.bind_project(project_id) if project_id else None
        # A project loop works in its chat's sandbox, where the project folder is mounted.
        session_id = chat_id if project_ctx else f"loop-{loop_id}"
        await lifecycle.emit_started(loop_id=loop_id)
        await run_db(store.commit_start, objective=goal.objective, is_resume=is_resume, session_id=session_id)

        with lifecycle.bind_tool_context():
            result = await run_autonomous_loop(
                loop_id=loop_id,
                user_id=user_id,
                goal_spec=goal,
                budget=limits,
                model_name=model_name,
                model_provider_id=model_provider_id,
                evaluator_model=evaluator_model,
                worker_max_iters=worker_max_iters,
                session_id=session_id,
                hitl_enabled=hitl_enabled,
                enable_thinking=enable_thinking,
                chat_mode=chat_mode,
                emit=store.emit,
                is_cancelled=lambda: control.is_run_cancelled(run_id),
                load_ledger=store.load_ledger,
                save_ledger=store.save_ledger,
                poll_steering=store.poll_steering,
                project_ctx=project_ctx,
                chat_id=chat_id,
                automation_run=automation_run,
                tenant_id=await run_db(tenant_of, user_id),
            )
        await store.complete(goal.objective, result)
    except asyncio.CancelledError:
        await lifecycle.handle_cancelled(
            on_fenced_cancelled=store.persist_partial,
            partial_effect_factory=store.partial_effect,
        )
    except Exception as exc:  # noqa: BLE001
        await lifecycle.handle_exception(exc, partial_effect_factory=store.partial_effect)
    finally:
        await lifecycle.close()
