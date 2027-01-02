"""Read files from the active sandbox."""

from __future__ import annotations

import logging
from typing import Any

from agentscope.tool import Toolkit
from agentscope.tool._response import ToolChunk
from core.agent.assembly.tools.definitions import function_tool
from core.agent.tools.files.read_image_tool import native_image, transcribe_image
from core.agent.tools.results import ToolFailure, answered
from core.agent.tools.workspace_access import WorkspaceAccess
from core.models.vision import VisionMode, sniff_mime
from core.workspace.sandbox import SandboxConnectError, SandboxError
from core.workspace.sandbox.path_rules.resolution import space_metadata
from core.workspace.sandbox.permissions.tickets import PermissionEnforcementError
from fastapi import HTTPException

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 2000
MAX_LIMIT = 2000
MAX_TEXT_BYTES = 5 * 1024 * 1024

_INTRO = (
    "读取文本文件，返回带行号的内容（``cat -n`` 风格）。\n\n"
    "- 二进制文档（docx/pdf/xlsx/pptx）返回 ``type=binary``，用 Bash 调文档工具处理；\n"
)
_IMAGE_NOTE = {
    "native": "  **图片**（png/jpg/gif/webp）直接以图片返回，你能看到原图；其余返回 type=binary。\n",
    "bridge": "  **图片**返回视觉模型的转写证据（``type=image_evidence``），追问图中细节改用\n"
    "  ``read_image(file_path=..., focus=...)``；其余返回 type=binary。\n",
    "none": "  **图片**当前模型无法读取，返回 type=binary；其余二进制同样返回 type=binary。\n",
}
_USAGE = (
    "- 默认读前 2000 行；超长文件用 ``offset``(1-indexed) + ``limit`` 分段。\n"
    "- 只需读要改的片段：``Edit``/``Write`` 不要求先 Read。\n\n"
    "Args:\n"
    "    file_path (`str`): 文件绝对路径。默认沙盒 ``/workspace/...``；\n"
    "        仅当用户要看他「我的空间」的文件时用 ``/myspace/...``。\n"
    "    offset (`int`): 起始行号（1-indexed），默认 0 表示从头读。\n"
    "    limit (`int`): 最多读取行数，默认 0 = 2000，硬上限 2000。\n\n"
    "Returns:\n"
    "    JSON: ``{type: 'text', file_path, content, start_line, end_line,\n"
    "             total_lines, truncated, hint?}``，或 ``{type: 'binary',\n"
    "             ...}`` / ``{type: 'too_large', ...}`` / ``{error: '...'}``。\n"
)


def _is_binary(blob: bytes) -> bool:
    return b"\x00" in blob[:8192]


async def _image_evidence(content: bytes, file_path: str) -> dict[str, Any] | None:
    """What the vision bridge reads in an image; None when it is no image or was not read."""
    try:
        if sniff_mime(content) is None:
            return None
        payload = await transcribe_image(content, label=file_path)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[read] vision transcription failed for %s: %s", file_path, exc)
        return None
    return payload and {**payload, "file_path": file_path, "size": len(content)}


async def _as_image(
    content: bytes, file_path: str, meta: dict[str, Any], vision_mode: VisionMode
) -> dict[str, Any] | ToolChunk | None:
    if vision_mode == "native":
        return await native_image(content, file_path, {"file_path": file_path, **meta})
    if vision_mode == "bridge" and (evidence := await _image_evidence(content, file_path)):
        return {**evidence, **meta}
    return None


def _format_with_line_numbers(text: str, start_line: int, end_line: int) -> str:
    return "\n".join(
        f"{i:6d}\t{line}"
        for i, line in enumerate(text.splitlines(), start=start_line)
        if i <= end_line
    )


async def _read_bytes(access: WorkspaceAccess, physical: str) -> bytes:
    try:
        return await access.read(physical)
    except PermissionEnforcementError as exc:
        raise ToolFailure(str(exc), blocked=True) from exc
    except HTTPException as exc:
        raise ToolFailure(exc.detail, status=exc.status_code) from exc
    except SandboxConnectError as exc:
        raise ToolFailure(f"沙盒连接失败: {exc}") from exc
    except OSError as exc:
        raise ToolFailure(f"读取文件失败: {exc}") from exc
    except SandboxError as exc:
        raise ToolFailure(f"读取失败: {exc}") from exc


async def read_file(
    access: WorkspaceAccess, vision_mode: VisionMode, file_path: str, offset: int, limit: int
) -> dict[str, Any] | ToolChunk:
    physical = await access.resolve(file_path)
    content = await _read_bytes(access, physical)
    meta = space_metadata(physical, access.user_id)

    def not_text(kind: str, hint: str) -> dict[str, Any]:
        return {
            "type": kind,
            **meta,
            "file_path": file_path,
            "physical_path": physical,
            "size": len(content),
            "hint": hint,
        }

    if _is_binary(content):
        image = await _as_image(content, file_path, meta, vision_mode)
        return image or not_text("binary", "使用 Bash 调用文档工具处理此文件。")
    if len(content) > MAX_TEXT_BYTES:
        return not_text(
            "too_large",
            f"文件超过 {MAX_TEXT_BYTES} 字节，请用 Bash 的 head/tail/sed切片，或用 offset/limit 参数分段读取。",
        )

    lines = content.decode("utf-8", errors="replace").splitlines()
    total = len(lines)
    start = max(1, int(offset or 0))
    end = min(start + min(int(limit or 0) or DEFAULT_LIMIT, MAX_LIMIT) - 1, total)
    payload = {
        "type": "text",
        "file_path": file_path,
        "physical_path": physical,
        **meta,
        "content": _format_with_line_numbers("\n".join(lines[start - 1 : end]), start, end),
        "start_line": start,
        "end_line": end,
        "total_lines": total,
        "truncated": end < total,
    }
    if end < total:
        payload["hint"] = (
            f'已截断（显示 {start}-{end}/{total} 行）。继续读后续：Read(file_path="{file_path}", offset={end + 1})'
        )
    return payload


def register_read(
    toolkit: Toolkit, access: WorkspaceAccess, *, vision_mode: VisionMode = "none"
) -> None:
    async def Read(file_path: str, offset: int = 0, limit: int = 0) -> ToolChunk:
        return await answered(read_file(access, vision_mode, file_path, offset, limit))

    Read.__doc__ = _INTRO + _IMAGE_NOTE[vision_mode] + _USAGE
    toolkit.append(function_tool(Read))
    logger.info("[factory] Registered Read tool (chat_id=%s)", access.chat_id)
