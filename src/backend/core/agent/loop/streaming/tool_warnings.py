"""Log, never block, tool calls that suggest the model wavers between overlapping tools."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

# Office MCP prefixes: semantically overlap with Bash's do-anything capability (two paths to the same thing).
_OFFICE_PREFIXES = ("word_", "excel_", "ppt_", "pdf_")
# Wrongly modifying the user's private drive is the highest risk (the permission gate is the
# hard safeguard; here we only observe who writes /myspace).
_MYSPACE_WRITE_TOOLS = {"Write", "Edit", "Delete", "Move"}
_PATH_ARGS = ("path", "file_path", "src_path", "dst_path", "dest_path")


def _overlaps(seen: set[str]) -> dict[str, str]:
    found = {}
    if "Bash" in seen and any(name.startswith(_OFFICE_PREFIXES) for name in seen):
        found["bash_vs_office"] = (
            "[tool-soft-warn] Bash 与 Office MCP 同一 run 共现 "
            f"(seen={sorted(seen)}) —— 可能语义摇摆，灰度观测"
        )
    if "Read" in seen and "view_text_file" in seen:
        found["read_vs_view"] = (
            "[tool-soft-warn] Read 与 view_text_file 同一 run 共现 "
            "—— 读文件路径可能混淆，灰度观测"
        )
    return found


def note_tool_call(seen: set[str], name: str, args: Any) -> None:
    """Add the call to the run's ``seen`` tools; warn once per overlap it completes."""
    before = _overlaps(seen)
    seen.add(name)
    for overlap, message in _overlaps(seen).items():
        if overlap not in before:
            logger.warning("%s", message)
    if name not in _MYSPACE_WRITE_TOOLS or not isinstance(args, dict):
        return
    for path in (args.get(key) for key in _PATH_ARGS):
        if isinstance(path, str) and (path.startswith("/myspace") or "/myspace/" in path):
            logger.warning(
                "[tool-soft-warn] %s 写 /myspace 路径 %s "
                "—— 合并后最高风险点（§13 硬保险负责拦截），灰度观测",
                name,
                path,
            )
            return
