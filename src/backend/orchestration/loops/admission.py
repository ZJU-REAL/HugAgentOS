"""Admit durable autonomous Loop runs."""

from __future__ import annotations

from typing import Any, Dict, Optional

import core.runs.ownership as ownership
from core.foundation.db.models import ChatRun
from core.foundation.db.threads import run_db, run_in_session
from core.foundation.infra.logging import get_logger

logger = get_logger(__name__)


async def start_autonomous_loop_run(
    *,
    loop_id: str,
    chat_id: str,
    user_id: str,
    goal_spec: Dict[str, Any],
    budget: Dict[str, Any],
    model_name: Optional[str] = None,
    model_provider_id: Optional[str] = None,
    evaluator_model: Optional[str] = None,
    worker_max_iters: int = 15,
    hitl_enabled: bool = False,
    enable_thinking: bool = False,
    chat_mode: Optional[str] = None,
    is_resume: bool = False,
    project_id: Optional[str] = None,
    automation_run: bool = False,
    on_accept=None,
) -> ChatRun:
    """Start an autonomous-loop run (background task + Redis Stream)."""
    if not chat_id:
        raise ValueError("chat_id is required to start an autonomous loop run")

    start_params = {
        "model_name": model_name,
        "model_provider_id": model_provider_id,
        "evaluator_model": evaluator_model,
        "worker_max_iters": worker_max_iters,
        "hitl_enabled": hitl_enabled,
        "enable_thinking": enable_thinking,
        "chat_mode": chat_mode,
        "automation_run": automation_run,
    }
    initial_args = {
        "loop_id": loop_id,
        "goal_spec": goal_spec,
        "budget": budget,
        **start_params,
        "is_resume": is_resume,
        "project_id": project_id,
    }
    request_payload = {"kind": "autonomous_loop", "chat_id": chat_id, **initial_args}

    try:
        from features.automation.loops import LoopService as _LoopSvc

        await run_in_session(lambda db: _LoopSvc(db).save_start_params(loop_id, start_params))
    except Exception:  # noqa: BLE001 - param snapshot failure must not block launch
        logger.warning("loop start_params persist failed", exc_info=True)

    run = await run_db(
        ownership.create_run_record,
        on_accept=on_accept,
        chat_id=chat_id,
        user_id=user_id,
        request_payload=request_payload,
        recovery_snapshot={
            "kind": "autonomous_loop",
            "initial_args": initial_args,
            "worker_args": {
                "context": {
                    "model_name": model_name,
                    "model_provider_id": model_provider_id,
                    "chat_mode": chat_mode,
                    "project_ctx": {"project_id": project_id} if project_id else None,
                    "automation_run": automation_run,
                }
            },
        },
    )
    from orchestration.pending import dispatch_pending

    await dispatch_pending(run)
    logger.info("autonomous_loop_run_started", run_id=run.run_id, loop_id=loop_id, user_id=user_id)
    return run
