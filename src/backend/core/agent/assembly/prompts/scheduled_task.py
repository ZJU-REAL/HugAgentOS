"""定时任务自动执行时挂载的历史工具与专用提示词。"""

from __future__ import annotations

from typing import Any, Mapping

from core.agent.assembly.prompts.draft import PromptDraft
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import logger
from core.agent.assembly.tools.assembled import AssembledTools
from core.agent.prompt_pool import rendering as prompt_rendering
from core.agent.tools.reading import task_history_tool
from core.foundation.db.threads import run_db

_TASK_HISTORY_TOOL = "list_task_history"


def is_scheduled_task_turn(context: Mapping[str, Any]) -> bool:
    """本轮是否由定时任务自动触发。

    用户在任务还没跑完时排队的追问会沿用同一份上下文接着执行（``handoff_queue_id``），
    ``automation_run`` 仍为真，但那一轮是在回答用户，不是任务的自动执行。
    """
    return bool(context.get("automation_run")) and not context.get("handoff_queue_id")


def _prompt_text() -> str:
    """激活版本的正文。管理员停用或清空后就是空串，不退回随代码发布的默认文本。"""
    return "\n\n".join(
        content
        for part in prompt_rendering.effective_parts("automation_task")
        if part.get("is_enabled", True) and (content := (part.get("content") or "").strip())
    )


async def attach_scheduled_task(
    request: AgentRequest, tools: AssembledTools, draft: PromptDraft
) -> None:
    """注册 ``list_task_history`` 并追加提示词；工具挂不上时两者都不出现。"""
    if (
        not request.scheduled_task_turn
        or not request.chat_id
        or not request.current_user_id
        or request.disable_tools
        or _TASK_HISTORY_TOOL in tools.hidden_tool_names
        or not task_history_tool.register_list_task_history(
            tools.native, user_id=request.current_user_id, chat_id=request.chat_id
        )
    ):
        return
    draft.append(
        "runtime/automation_task",
        await run_db(_prompt_text),
        origin="prompt-version:automation_task",
        trust="admin",
        priority=845,
        cache_class="capability_set",
        version="1",
    )
    logger.info("[factory] scheduled task history tool registered (chat_id=%s)", request.chat_id)
