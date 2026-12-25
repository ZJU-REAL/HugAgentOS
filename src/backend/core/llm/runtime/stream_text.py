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
    # Every match opens with the literal prefix: find it at memchr speed and let
    # the regex start there, so a large result without one is not regex-scanned.
    start = s.find(llm_constants.HTTP_ERR_PREFIX)
    return start >= 0 and llm_constants.HTTP_ERR_RE.search(s, start) is not None
