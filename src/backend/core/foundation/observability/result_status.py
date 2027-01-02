"""Whether a tool call failed, judged from its declared status and from what it returned."""

from __future__ import annotations

import json
import re
from typing import Any, Optional

# The \u escapes that can spell a letter of "error" (JSON allows either hex case).
_ERROR_LETTER_ESCAPE = re.compile(r"\\u00(?:65|72|6[fF])")


def payload_carries_error(res: Any) -> bool:
    """True when top-level dict / JSON object (or MCP text block) carries a truthy ``error``."""
    payload = res
    if isinstance(payload, (list, tuple)):
        return any(
            payload_carries_error(blk.get("text"))
            for blk in payload
            if isinstance(blk, dict) and isinstance(blk.get("text"), str)
        )
    if isinstance(payload, str):
        # JSON spells the key literally or escapes some of its letters; with
        # neither present no parse can find it, so most results skip the parse
        # (escaped non-ASCII text, such as Chinese, does not count).
        if '"error"' not in payload and not _ERROR_LETTER_ESCAPE.search(payload):
            return False
        text = payload.strip()
        if not text.startswith("{"):
            return False
        try:
            payload = json.loads(text)
        except Exception:  # noqa: BLE001
            return False
    return isinstance(payload, dict) and bool(payload.get("error"))


def effective_status(declared: Optional[str], result: Any) -> str:
    """声明的状态优先，但"成功"要经得起载荷检验。

    只认**顶层** error，且只认 dict / 能解析成 dict 的 JSON 串——正文里出现 error 字样的
    正常内容（比如搜到一篇讲错误码的网页）不该被误判成故障。
    """
    status = declared or "success"
    if status != "success":
        return status
    return "failed" if payload_carries_error(result) else "success"
