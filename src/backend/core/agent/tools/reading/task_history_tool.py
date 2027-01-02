"""定时任务历史工具：让一次定时执行看得到同一任务以往的结果。

周期任务每次触发都是全新会话，模型只看得到任务提示词，"每天推荐一篇"就会反复推荐
同一篇。``list_task_history`` 补上这段历史。任务由当前会话定位，模型不传任务 ID，
也就无从读到别的任务或别人的任务。
"""

from __future__ import annotations

import asyncio
import logging

from core.agent.assembly.tools.definitions import function_tool
from core.agent.tools.results import resp_json
from core.foundation.harness.registry.reading import task_history_query

logger = logging.getLogger(__name__)


def register_list_task_history(toolkit, *, user_id: str, chat_id: str) -> bool:
    """注册只读工具 ``list_task_history``；查询服务未注册时返回 False 且不加工具。"""

    query = task_history_query()
    if query is None or not user_id or not chat_id:
        return False

    async def list_task_history(limit: int = 30, keyword: str = ""):
        """查看当前定时任务以往各次成功执行的结果，按时间从新到旧，不含本次执行。

        任务要求推荐、选题、轮换或避免重复时，先调用本工具，再决定这次的内容。
        不需要任务 ID，系统会自动定位当前任务。

        返回 total（符合条件的总次数）和 runs；每条含 date（执行日期）、result（结果开头
        200 字）、chat_id。要看某一次的全文，用 read_chat 读取该 chat_id。

        确认某一项以前是否推荐过：把它的名称传给 keyword。关键词会在该任务全部历史结果的
        全文中查找，不受 limit 和 200 字限制；total 为 0 表示没有出现过。请用名称里连续且有
        辨识度的一段，不带书名号等符号；一次只查一项，多个词不会分开匹配。

        Args:
            limit: 最多返回多少条，默认 30，范围 1–100。
            keyword: 可选，只返回全文包含这段文字的结果，不区分大小写。
        """
        try:
            return resp_json(
                await asyncio.to_thread(
                    query,
                    user_id=user_id,
                    chat_id=chat_id,
                    limit=limit,
                    keyword=keyword,
                )
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[task-history] query failed: %s", exc, exc_info=True)
            return resp_json({"ok": False, "error": "查询定时任务历史失败，请稍后重试"})

    toolkit.append(function_tool(list_task_history))
    return True
