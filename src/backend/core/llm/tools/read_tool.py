"""Read files from the active sandbox."""

from __future__ import annotations

import logging
from typing import Optional

from agentscope.tool import Toolkit, ToolResponse

from core.llm.factory.tools.definitions import function_tool
from core.models.vision import VisionMode
from core.projects.edition import ProjectScope
from core.sandbox.workspace.resolution import space_metadata
from ._common import (
    read_sandbox_or_local_file, resolve_authorized_path, resolve_sandbox_session,
    resp_image, resp_json, response_metadata,
)

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 2000
MAX_LIMIT = 2000
MAX_TEXT_BYTES = 5 * 1024 * 1024

_IMAGE_NOTE = {
    "native": "  **图片**（png/jpg/gif/webp）直接以图片返回，你能看到原图；其余返回 type=binary。\n",
    "bridge": "  **图片**返回视觉模型的转写证据（``type=image_evidence``），追问图中细节改用\n"
    "  ``read_image(file_path=..., focus=...)``；其余返回 type=binary。\n",
    "none": "  **图片**当前模型无法读取，返回 type=binary；其余二进制同样返回 type=binary。\n",
}


def _is_binary(blob: bytes) -> bool:
    return b"\x00" in blob[:8192]


async def _read_image_as_evidence(content_bytes: bytes, file_path: str) -> Optional[dict]:
    try:
        from core.models.vision import sniff_mime
        from .read_image_tool import transcribe_image

        if sniff_mime(content_bytes) is None:
            return None
        if (payload := await transcribe_image(content_bytes, label=file_path)) is None:
            return None
        return {**payload, "file_path": file_path, "size": len(content_bytes)}
    except Exception as exc:  # noqa: BLE001
        logger.warning("[read] vision transcription failed for %s: %s", file_path, exc)
        return None


async def _image_response(
    content_bytes: bytes, file_path: str, vision_mode: VisionMode,
) -> Optional["ToolResponse"]:  # type: ignore[name-defined]
    if vision_mode == "native":
        from core.models.vision import sniff_mime
        from core.models.vision.service import MAX_IMAGE_BYTES

        mime = sniff_mime(content_bytes)
        if mime is None or len(content_bytes) > MAX_IMAGE_BYTES:
            return None
        return await resp_image(content_bytes, mime, name=file_path, meta={"file_path": file_path})
    if vision_mode == "bridge":
        payload = await _read_image_as_evidence(content_bytes, file_path)
        return resp_json(payload) if payload is not None else None
    return None


def _format_with_line_numbers(text: str, start_line: int, end_line: int) -> str:
    return "\n".join(f"{i:6d}\t{line}" for i, line in enumerate(text.splitlines(), start=start_line) if i <= end_line)


def register_read(
    toolkit: Toolkit, *, chat_id: Optional[str] = None, sandbox_session_id: Optional[str] = None,
    user_id: Optional[str] = None, project_folder_name: Optional[str] = None,
    scope: Optional[ProjectScope] = None, vision_mode: VisionMode = "none",
) -> None:
    """Register the ``Read`` tool."""
    _sess = resolve_sandbox_session(sandbox_session_id, chat_id)

    async def Read(file_path: str, offset: int = 0, limit: int = 0) -> "ToolResponse":  # type: ignore[name-defined]
        from core.config.local_mode import local_mode_enabled as _local_on
        from core.sandbox import SandboxConnectError as _SCE, SandboxError as _SE, get_sandbox_provider as _get_provider
        from core.sandbox.permissions.dispatch_models import PermissionEnforcementError
        from fastapi import HTTPException

        physical, err_resp = await resolve_authorized_path(
            file_path, project_folder_name=project_folder_name, scope=scope, user_id=user_id, session_id=_sess,
        )
        if err_resp is not None or physical is None:
            return err_resp

        try:
            content_bytes = await read_sandbox_or_local_file(
                _get_provider(), _sess, physical, user_id=user_id, is_local=_local_on(),
            )
        except PermissionEnforcementError as exc:
            return resp_json({"error": str(exc), "blocked": True})
        except HTTPException as exc:
            return resp_json({"error": exc.detail, "status": exc.status_code})
        except _SCE as exc:
            return resp_json({"error": f"沙盒连接失败: {exc}"})
        except OSError as exc:
            return resp_json({"error": f"读取文件失败: {exc}"})
        except _SE as exc:
            return resp_json({"error": f"读取失败: {exc}"})

        meta = space_metadata(physical, user_id)
        if _is_binary(content_bytes):
            if (image_resp := await _image_response(content_bytes, file_path, vision_mode)) is not None:
                return response_metadata(image_resp, meta)
            return resp_json({
                "type": "binary", **meta, "file_path": file_path, "physical_path": physical,
                "size": len(content_bytes), "hint": "使用 Bash 调用文档工具处理此文件。",
            })
        if len(content_bytes) > MAX_TEXT_BYTES:
            return resp_json({
                "type": "too_large", **meta, "file_path": file_path, "physical_path": physical,
                "size": len(content_bytes),
                "hint": f"文件超过 {MAX_TEXT_BYTES} 字节，请用 Bash 的 head/tail/sed切片，或用 offset/limit 参数分段读取。",
            })

        try:
            text = content_bytes.decode("utf-8")
        except UnicodeDecodeError:
            text = content_bytes.decode("utf-8", errors="replace")

        all_lines = text.splitlines()
        total_lines = len(all_lines)
        req_offset, req_limit = max(0, int(offset or 0)), int(limit or 0)
        start = max(1, req_offset or 1) if (req_offset > 0 or req_limit > 0) else 1
        eff_limit = min(req_limit or DEFAULT_LIMIT, MAX_LIMIT)
        end = min(start + eff_limit - 1, total_lines)
        truncated = end < total_lines

        payload = {
            "type": "text", "file_path": file_path, "physical_path": physical, **meta,
            "content": _format_with_line_numbers("\n".join(all_lines[start - 1 : end]), start, end),
            "start_line": start, "end_line": end, "total_lines": total_lines, "truncated": truncated,
        }
        if truncated:
            payload["hint"] = f'已截断（显示 {start}-{end}/{total_lines} 行）。继续读后续：Read(file_path="{file_path}", offset={end + 1})'
        return resp_json(payload)

    Read.__doc__ = (
        "读取文本文件，返回带行号的内容（``cat -n`` 风格）。\n\n"
        "- 二进制文档（docx/pdf/xlsx/pptx）返回 ``type=binary``，用 Bash 调文档工具处理；\n"
        + _IMAGE_NOTE[vision_mode]
        + "- 默认读前 2000 行；超长文件用 ``offset``(1-indexed) + ``limit`` 分段。\n"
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
    toolkit.append(function_tool(Read))
    logger.info("[factory] Registered Read tool (chat_id=%s)", chat_id)
