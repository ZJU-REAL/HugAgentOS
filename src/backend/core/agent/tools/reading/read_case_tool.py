"""``read_case``: read one case from the case library in full.

Text appended to SKILL.md lists related cases by id and summary; the model calls this
tool for a case it wants in full. The reader is registered by the case library module
(``core.foundation.harness.registry.reading``); without it the tool is not offered.
"""

from __future__ import annotations

import asyncio
import logging

from core.agent.assembly.tools.definitions import function_tool
from core.agent.tools.results import resp_json
from core.foundation.harness.registry.reading import has_case_reader
from core.foundation.harness.registry.reading import read_case as read_registered_case

logger = logging.getLogger(__name__)


def register_read_case(toolkit, *, user_id: str) -> bool:
    """Register the read-only ``read_case`` tool; False (and no tool) without a reader."""
    if not has_case_reader() or not user_id:
        return False

    async def read_case(case_id: str):
        """读取案例库中一条案例的全文（问题、处理过程、要点）。

        技能说明末尾列出的相关案例只有编号和摘要；需要参考某条案例的完整做法时，
        传入它的编号调用本工具。

        Args:
            case_id: 案例编号，取自技能说明中列出的案例。
        """
        case_id = str(case_id or "").strip()
        if not case_id:
            return resp_json({"ok": False, "error": "请提供案例编号"})
        try:
            text = await asyncio.to_thread(read_registered_case, case_id, user_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[read_case] reader failed for %s: %s", case_id, exc, exc_info=True)
            return resp_json({"ok": False, "error": "读取案例失败，请稍后重试"})
        if not text:
            return resp_json({"ok": False, "error": f"案例 {case_id} 不存在或无权查看"})
        return resp_json({"ok": True, "case_id": case_id, "content": text})

    tool = function_tool(read_case)
    tool.is_read_only = True
    toolkit.append(tool)
    return True
