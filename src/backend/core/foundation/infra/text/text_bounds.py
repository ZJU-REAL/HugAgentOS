# -*- coding: utf-8 -*-
"""工具结果「展示副本」的体积上限——唯一真源。

裁的只是**推给浏览器的那一份**：模型侧永远拿完整内容（超长由 AgentScope 的截断 +
``core/agent/context/offloader`` 负责），数据库里 ``ChatMessage.tool_calls`` 也存完整的一份。

为什么必须裁：``read_file`` 单次可以返回 5MB 文本，原样进 SSE、浏览器内存和聊天树后，
每次重渲染都要再遍历一遍，实测足以把标签页拖垮。

**裁剪必须保持 JSON 结构不变。** 前端的专用渲染器（知识库列表、搜索结果、通用列表卡片）
按字段名认结构，把结果整体换成预览字符串会让它们退化成裸 JSON。所以只削**超长的字符串
叶子**，键、层级、数组长度一律不动。

阈值取得很宽，正常的检索结果、报告、代码都远在其下；只有把一整个大文件塞进结果才会命中。
"""
from __future__ import annotations

import re
from typing import Any, Callable, Tuple

# 单个字符串字段推给前端的上限（字符数）。
DISPLAY_STRING_MAX = 50_000
# 整份结果里所有字符串加起来的上限，挡住"一万个各 4 万字的字段"；超出后剩余字段按 DISPLAY_TAIL_STRING_MAX 收紧。
DISPLAY_TOTAL_MAX = 300_000
# 总预算耗尽后，后续字符串字段还能保留多少。
DISPLAY_TAIL_STRING_MAX = 2_000
# 递归深度上限：结果来自外部 MCP，不能假设它不会自引用/嵌套过深。
DISPLAY_MAX_DEPTH = 24


_LIVE_NOTE = "模型已拿到全文，完整副本也已存入本条消息的记录"
_HISTORY_NOTE = "展开这张工具卡即可按需取回完整内容"


def _clip(text: str, keep: int, note: str) -> str:
    """截到 keep 字，并在末尾写清楚被截了多少——别让用户以为这就是全部。"""
    total = len(text)
    return (
        text[:keep]
        + f"\n\n〔内容过长，此处只显示前 {keep:,} 字；完整内容共 {total:,} 字，{note}〕"
    )


# 历史列表（GET /messages）用的**更紧**的一档：翻一页就是几十条消息。
HISTORY_STRING_MAX = 2_000
HISTORY_TOTAL_MAX = 20_000


def bound_result_for_display(
    value: Any,
    *,
    string_max: int = DISPLAY_STRING_MAX,
    total_max: int = DISPLAY_TOTAL_MAX,
    tail_string_max: int = DISPLAY_TAIL_STRING_MAX,
    note: str = _LIVE_NOTE,
) -> Tuple[Any, bool]:
    """返回 (裁剪后的展示副本, 是否发生过裁剪)。

    入参不会被修改：命中裁剪的分支会重建对象，没命中的分支原样复用引用。
    """
    state = {"budget": total_max, "clipped": False}

    def walk(node: Any, depth: int) -> Any:
        if depth > DISPLAY_MAX_DEPTH:
            return node
        if isinstance(node, str):
            keep = string_max if state["budget"] > 0 else tail_string_max
            state["budget"] -= len(node)
            if len(node) <= keep:
                return node
            state["clipped"] = True
            return _clip(node, keep, note)
        if isinstance(node, dict):
            out = {}
            changed = False
            for key, item in node.items():
                new_item = walk(item, depth + 1)
                if new_item is not item:
                    changed = True
                out[key] = new_item
            return out if changed else node
        if isinstance(node, (list, tuple)):
            items = [walk(item, depth + 1) for item in node]
            if all(new is old for new, old in zip(items, node)):
                return node
            return items if isinstance(node, list) else tuple(items)
        return node

    return walk(value, 0), state["clipped"]


def bound_result_for_history(value: Any) -> Tuple[Any, bool]:
    """历史列表用的紧档裁剪：只留够认出内容的梗概。

    完整正文由 ``GET /v1/chats/{chat_id}/messages/{message_id}/tool-calls/{tool_id}``
    在用户展开工具卡时按需回取。
    """
    return bound_result_for_display(
        value,
        string_max=HISTORY_STRING_MAX,
        total_max=HISTORY_TOTAL_MAX,
        tail_string_max=HISTORY_STRING_MAX // 4,
        note=_HISTORY_NOTE,
    )


def clip_text(
    text: Any,
    limit: int,
    *,
    suffix: str = "…",
    collapse_newlines: bool = False,
    rstrip: bool = False,
    reserve_suffix: bool = False,
) -> str:
    """Trim ``text`` to ``limit`` characters with an optional ellipsis suffix."""
    value = str(text or "").strip()
    if collapse_newlines:
        value = re.sub(r"\n{3,}", "\n\n", value)
    if len(value) <= limit:
        return value
    head = value[: max(0, limit - len(suffix))] if reserve_suffix else value[:limit]
    if rstrip:
        head = head.rstrip()
    return head + suffix


def largest_fitting(low: int, high: int, fits: Callable[[int], bool]) -> int:
    """Largest ``n`` in ``[low, high]`` with ``fits(n)``, or ``low`` when none does.

    ``fits`` must be monotone: once a size fits, every smaller one does too.
    Checks ``high`` first, so input already within budget costs one call.
    """
    if fits(high):
        return high
    while low < high:
        mid = (low + high + 1) // 2
        if fits(mid):
            low = mid
        else:
            high = mid - 1
    return low
