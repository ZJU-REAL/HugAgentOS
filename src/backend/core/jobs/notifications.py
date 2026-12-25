"""Best-effort conversation progress and wake notifications."""

import logging
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)

_PROGRESS_COUNTS = ("total", "settled", "done", "failed", "not_found", "running", "pending")


def _push(chat_id: Optional[str], site: str, build: Callable[[], Dict[str, Any]]) -> None:
    """把 ``build()`` 的事件推到主对话的 subagent_event 旁路；没有监听者就什么都不推。"""
    if not chat_id:
        return
    try:
        from core.llm.subagents import stream as _subagent_stream

        if _subagent_stream.is_active(chat_id):
            _subagent_stream.push(chat_id, build())
    except Exception as fallback_error:  # noqa: BLE001 —— 进度是尽力而为，永远不该拖垮作业
        from core.infra.failures import record_best_effort_failure

        record_best_effort_failure(f"core.jobs.notifications:{site}", fallback_error)


def emit_progress(chat_id: Optional[str], note: str) -> None:
    """活性信号：转译成 model_progress 喂主 run 的无活动看门狗。

    长作业期间主对话没有任何可渲染输出，缺了这条会被 600s 看门狗当成卡死强杀。

    ⚠️ 它**只喂看门狗**：``sub_type="progress"`` 在 workflow 里被折叠成 model_progress，
    而 model_progress 不写流。要让用户看见进度得走下面的 ``_emit_ui_progress``。
    """
    _push(
        chat_id,
        "_emit_progress",
        lambda: {
            "sub_type": "progress", "agent_id": "job", "agent_name": "批量作业", "note": note,
        },
    )


def _emit_ui_progress(
    chat_id: Optional[str], job_row_id: str, name: str, stats: Dict[str, Any]
) -> None:
    """把作业台账的实时数字打到主对话的 run_job 工具卡上。

    ``wait=True`` 的作业会把主对话在 run_job 里阻塞很久，期间没有任何模型输出或新工具
    调用；没有这条，前端只会一直转圈，用户要刷新页面才知道作业早跑完了。

    ``sub_type`` 不是 ``progress`` 就会被 workflow 原样下发，并被 run 事件写入器
    （core.runs.events.writer）写进 run 的 Redis 流（断线续播也能重放）；``attach_subagent_step``
    不认这个 sub_type，所以**不落**持久化工具日志——刷新后由 tool_result 说明结局。

    ``parent_tool_id`` 取自 ActingToolCallIdMiddleware 写好的 ContextVar：驱动跑在
    run_job 这次工具调用的同一条任务链上（``wait=False`` 的后台 task 也继承了这份
    上下文副本），前端据此把进度贴到正确的卡片上。
    """

    def event() -> Dict[str, Any]:
        try:
            from core.harness.tool_call_context import CURRENT_TOOL_CALL_ID

            parent_tool_id = CURRENT_TOOL_CALL_ID.get("") or ""
        except Exception:  # noqa: BLE001
            parent_tool_id = ""
        return {
            "sub_type": "job_progress",
            "parent_tool_id": parent_tool_id,
            "parent_tool_name": "run_job",
            "agent_id": "job",
            "agent_name": "批量作业",
            "job_id": job_row_id,
            "job_name": name or "",
            **{key: int(stats.get(key, 0) or 0) for key in _PROGRESS_COUNTS},
        }

    _push(chat_id, "_emit_ui_progress", event)


async def _maybe_wake(job_row_id: str) -> None:
    """作业终态后叫醒会话（幂等；失败只记日志，不影响作业结果）。"""
    try:
        from core.chat.runtime.job_wakeup import wake_on_job_finish

        await wake_on_job_finish(job_row_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[job] wake failed job=%s: %s", job_row_id, exc)


async def _maybe_wake_progress(
    job_row_id: str, *, stats: Dict[str, Any], budget_left: Dict[str, Any], stalled: bool
) -> None:
    """中途播报进度（失败只记日志，绝不影响作业本身）。"""
    try:
        from core.chat.runtime.job_wakeup import wake_on_job_progress

        await wake_on_job_progress(
            job_row_id, stats=stats, budget_left=budget_left, stalled=stalled
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[job] progress wake failed job=%s: %s", job_row_id, exc)
