"""Detect tool error text in a tool result."""
from __future__ import annotations
from core.llm import constants as llm_constants

def looks_like_tool_error(content: str) -> bool:
    if not content:
        return False
    s = content.strip()
    if not s:
        return False
    head = s[:64]
    if s.startswith(('{"error"', "{'error'", '{"ok": false', '{"ok":false')):
        return True
    if '"ok": false' in head or '"ok":false' in head:
        return True
    if s.startswith(("Error executing tool", "Error: ", "Traceback (most recent call last)")):
        return True
    if "validation error for" in head:
        return True
    if "不存在或已删除" in s or "无权访问" in head:
        return True
    if llm_constants.HTTP_ERR_RE.search(s):
        return True
    return False
