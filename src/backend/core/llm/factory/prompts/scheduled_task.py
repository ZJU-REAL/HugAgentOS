"""定时任务自动执行时挂载的历史工具与专用提示词。"""

from __future__ import annotations

from typing import Any, Mapping

from core.db.threads import run_db
from core.llm import prompt_rendering
from core.llm.factory.request import AgentRequest

TASK_HISTORY_TOOL = "list_task_history"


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
    request: AgentRequest,
    system_prompt: str,
    *,
    toolkit,
    hidden_tools,
    manifest_builder,
    log,
) -> str:
    """注册 ``list_task_history`` 并追加提示词；工具挂不上时两者都不出现。"""
    if (
        not request.scheduled_task_turn
        or not request.chat_id
        or not request.current_user_id
        or request.disable_tools
        or TASK_HISTORY_TOOL in hidden_tools
    ):
        return system_prompt

    from core.llm import tools

    if not tools.register_task_history_tool(
        toolkit, user_id=request.current_user_id, chat_id=request.chat_id
    ):
        return system_prompt

    section = await run_db(_prompt_text)
    if section:
        system_prompt += "\n\n" + section
        manifest_builder.add_prompt_section(
            "runtime/automation_task",
            section,
            origin="prompt-version:automation_task",
            trust="admin",
            priority=845,
            cache_class="capability_set",
            version="1",
        )
    log.info("[factory] scheduled task history tool registered (chat_id=%s)", request.chat_id)
    return system_prompt
