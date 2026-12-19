"""Bind autonomous Loop execution to leases and transactional checkpoints."""

from __future__ import annotations

import asyncio
import typing as _typing
from typing import Any, Dict, List, Optional

import core.chat.service as services_ChatService_module
import core.db.engine as engine
import core.runs.events.writer as writer
import core.runs.journal as run_journal
import core.runs.ownership as ownership  # noqa: F401 - monkeypatched by tests
import core.runs.runtime as runtime
import orchestration.loops.presentation as _orchestration_loops_presentation
from core.db.threads import run_db, run_in_session
from core.infra.logging import get_logger
from orchestration._run_lifecycle import WorkflowRunLifecycle
from orchestration.loops.constants import LOOP_STATUS_ZH
from orchestration.loops.presentation import record_loop_event

logger = get_logger(__name__)


def _project_binding(db, project_id, chat_id):
    """The project context, and whether the loop's chat still needs binding to it."""
    from core.db.models import ChatSession
    from core.projects.edition import build_project_ctx

    project_ctx = build_project_ctx(db, project_id)
    if not project_ctx:
        return project_ctx, False
    sess = db.get(ChatSession, chat_id)
    return project_ctx, sess is not None and sess.project_id != project_id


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
    from features.automation.loops import LoopService as _LoopSvc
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

    owner = lifecycle.owner
    journal = lifecycle.journal
    offsets = lifecycle.offsets
    content_buf: _typing.List[str] = []
    tool_log: _typing.List[_typing.Dict[str, _typing.Any]] = []
    tool_idx: _typing.Dict[str, int] = {}
    conversational = True

    def _loop_message_effect(status: str):
        if not conversational:
            return None
        body = "".join(content_buf).strip()
        captured_tools = [dict(item) for item in tool_log]
        if not body and not captured_tools:
            return None

        def _commit(db) -> None:  # noqa: ANN001
            services_ChatService_module.ChatService(db).upsert_message(
                chat_id=chat_id,
                role="assistant",
                content=body,
                message_id=message_id,
                tool_calls=captured_tools or None,
                extra_data={"autonomous_loop": True, "loop_id": loop_id, "loop_status": status},
                commit=False,
            )

        return _commit

    def _partial_effect_with_op(status: str):
        effect = _loop_message_effect(status)
        if effect is None:
            return None, None
        return (
            effect,
            {
                "operation_type": "loop_partial_message_committed",
                "phase": "loop_partial_message_committed",
                "safety": "side_effect_committed",
                "payload": {"loop_id": loop_id, "message_id": message_id},
            },
        )

    def _persist_loop_partial() -> None:
        effect = _loop_message_effect("cancelled")
        if effect is None:
            return
        try:
            with engine.SessionLocal() as _db:
                effect(_db)
                _db.commit()
        except Exception:  # noqa: BLE001
            logger.warning(
                "autonomous_loop_cancelled_partial_persist_failed", run_id=run_id, exc_info=True
            )

    def _flush_loop_message(status: str = "running") -> None:
        commit_effect = _loop_message_effect(status)
        if commit_effect is None:
            return
        try:
            journal.append_operation(
                run_id,
                owner=owner,
                operation_type="loop_checkpoint_committed",
                phase="loop_checkpoint",
                safety="side_effect_committed",
                payload={"loop_id": loop_id, "message_id": message_id},
                commit_effect=commit_effect,
            )
        except run_journal.RunLeaseLost:
            raise
        except Exception:  # noqa: BLE001
            logger.warning("loop incremental persist failed", exc_info=True)

    async def _emit(event: Dict[str, Any], *, terminal: bool = False) -> None:
        await offsets.take(terminal=terminal)
        record_loop_event(event, content_buf, tool_log, tool_idx)
        await writer.xadd_event(run_id, offsets.last, event)
        if event.get("type") in ("requirement_passed", "iteration_evaluated"):
            await run_db(_flush_loop_message)

    lifecycle.set_emitter(_emit)

    gs = GoalSpec(
        objective=goal_spec.get("objective", ""),
        acceptance_criteria=goal_spec.get("acceptance_criteria", []) or [],
    )
    bud = LoopBudget(
        max_iters=int(budget.get("max_iters", 0) or 0),
        max_wall_clock_s=float(budget.get("max_wall_clock_s", 0) or 0),
        max_tokens=int(budget.get("max_tokens", 0) or 0),
    )
    project_ctx: _typing.Optional[_typing.Dict[str, _typing.Any]] = None
    session_id = f"loop-{loop_id}"

    def _load_ledger() -> Optional[Dict[str, Any]]:
        try:
            with engine.SessionLocal() as db:
                return _LoopSvc(db).load_ledger(loop_id)
        except Exception:  # noqa: BLE001
            logger.warning("loop load_ledger failed", exc_info=True)
            return None

    def _save_ledger(led: Dict[str, Any]) -> None:
        journal.append_operation(
            run_id,
            owner=owner,
            operation_type="loop_ledger_committed",
            phase="loop_checkpoint",
            safety="side_effect_committed",
            payload={"loop_id": loop_id},
            commit_effect=lambda db: _LoopSvc(db).save_ledger(loop_id, led, commit=False),
        )

    def _poll_steering() -> List[str]:
        try:
            found: _typing.List[str] = []
            journal.append_operation(
                run_id,
                owner=owner,
                operation_type="loop_steering_polled",
                phase="loop_checkpoint",
                safety="side_effect_committed",
                payload={"loop_id": loop_id},
                commit_effect=lambda db: found.extend(_LoopSvc(db).consume_steering(loop_id, commit=False)),
            )
            return found
        except run_journal.RunLeaseLost:
            raise
        except Exception:  # noqa: BLE001
            logger.warning("loop consume_steering failed", exc_info=True)
            return []

    try:
        if project_id:
            try:
                from core.db.models import ChatSession

                project_ctx, needs_binding = await run_in_session(_project_binding, project_id, chat_id)
                if project_ctx and needs_binding:
                    def _commit_project_binding(db) -> None:  # noqa: ANN001
                        sess = db.get(ChatSession, chat_id)
                        if sess is not None:
                            sess.project_id = project_id

                    await run_db(
                        journal.append_operation,
                        run_id,
                        owner=owner,
                        operation_type="loop_project_bound",
                        phase="pre_model",
                        safety="side_effect_committed",
                        payload={"loop_id": loop_id, "project_id": project_id},
                        commit_effect=_commit_project_binding,
                    )
            except run_journal.RunLeaseLost:
                raise
            except Exception:  # noqa: BLE001
                logger.warning("loop project_ctx resolve failed", exc_info=True)
                project_ctx = None
            session_id = chat_id if project_ctx else f"loop-{loop_id}"

        await lifecycle.emit_started(loop_id=loop_id)

        def _commit_loop_start(db) -> None:  # noqa: ANN001
            from features.automation.loops import LoopService

            if conversational and gs.objective and not is_resume:
                services_ChatService_module.ChatService(db).add_message(
                    chat_id=chat_id,
                    role="user",
                    content=gs.objective,
                    message_id=f"{message_id}_objective",
                    extra_data={"autonomous_loop": True, "loop_id": loop_id},
                    commit=False,
                )
            LoopService(db).mark_running(loop_id, workspace_session=session_id, commit=False)

        await run_db(
            journal.append_operation,
            run_id,
            owner=owner,
            operation_type="loop_started_committed",
            phase="pre_model",
            safety="side_effect_committed",
            payload={"loop_id": loop_id},
            commit_effect=_commit_loop_start,
        )

        from core.auth.tenancy import tenant_of

        with lifecycle.bind_tool_context():
            result = await run_autonomous_loop(
                loop_id=loop_id,
                user_id=user_id,
                goal_spec=gs,
                budget=bud,
                model_name=model_name,
                model_provider_id=model_provider_id,
                evaluator_model=evaluator_model,
                worker_max_iters=worker_max_iters,
                session_id=session_id,
                hitl_enabled=hitl_enabled,
                enable_thinking=enable_thinking,
                chat_mode=chat_mode,
                emit=_emit,
                is_cancelled=lambda: runtime.is_run_cancelled(run_id),
                load_ledger=_load_ledger,
                save_ledger=_save_ledger,
                poll_steering=_poll_steering,
                project_ctx=project_ctx,
                chat_id=chat_id,
                automation_run=automation_run,
                tenant_id=await run_db(tenant_of, user_id),
            )

        _asst_content: _typing.Optional[str] = None
        if conversational:
            _body = "".join(content_buf).strip()
            _status_zh = LOOP_STATUS_ZH.get(result.status, result.status)
            if _body:
                _asst_content = _body + (
                    f"\n\n---\n**{_status_zh}** · 共 {result.iterations} 轮"
                    + (f" · 最终分 {result.final_score}" if result.final_score is not None else "")
                )
            else:
                _asst_content = _orchestration_loops_presentation._loop_transcript_md(
                    gs.objective, result
                )

        def _commit_loop_result(db) -> None:  # noqa: ANN001
            from features.automation.loops import LoopService

            LoopService(db).persist_result(loop_id, result, commit=False)
            if _asst_content is not None:
                services_ChatService_module.ChatService(db).upsert_message(
                    chat_id=chat_id,
                    role="assistant",
                    content=_asst_content,
                    usage={"total_tokens": result.tokens_spent},
                    tool_calls=tool_log if tool_log else None,
                    extra_data={
                        "autonomous_loop": True,
                        "loop_id": loop_id,
                        "loop_status": result.status,
                    },
                    message_id=message_id,
                    commit=False,
                )

        run_status = (
            "completed"
            if result.status in ("completed", "budget_exhausted", "awaiting_human")
            else ("cancelled" if result.status == "cancelled" else "failed")
        )
        await lifecycle.complete(
            status=run_status,
            usage={"total_tokens": result.tokens_spent},
            commit_effect=_commit_loop_result,
            committed_operation={
                "operation_type": "loop_result_committed",
                "phase": "loop_result_committed",
                "safety": "side_effect_committed",
                "payload": {"loop_id": loop_id, "message_id": message_id},
            },
        )
    except asyncio.CancelledError:
        await lifecycle.handle_cancelled(
            on_fenced_cancelled=_persist_loop_partial,
            partial_effect_factory=_partial_effect_with_op,
        )
    except Exception as exc:  # noqa: BLE001
        await lifecycle.handle_exception(exc, partial_effect_factory=_partial_effect_with_op)
    finally:
        await lifecycle.close()
