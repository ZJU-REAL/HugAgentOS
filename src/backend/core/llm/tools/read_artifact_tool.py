"""read_artifact tool — on-demand paginated reading of uploaded artifacts (xlsx/pptx/text)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable, Optional

from agentscope.tool import Toolkit
from agentscope.tool._response import ToolChunk

from core.llm.factory.tools.definitions import function_tool
from core.llm.tools._tool_helpers import resp_json

logger = logging.getLogger(__name__)

_READ_ARTIFACT_DEFAULT_LIMIT = 4000
_READ_ARTIFACT_MAX_LIMIT = 20000


def _is_xlsx_meta(meta: dict) -> bool:
    return "spreadsheetml.sheet" in (meta.get("mime_type") or "").lower() or (meta.get("filename") or "").lower().endswith(".xlsx")


def _is_pptx_meta(meta: dict) -> bool:
    return "presentationml.presentation" in (meta.get("mime_type") or "").lower() or (meta.get("filename") or "").lower().endswith(".pptx")


def _probe_artifact(
    file_id: str, filename: str, user_id: Optional[str], label: str, parser: Callable[[bytes], Any], empty: Any,
) -> tuple[Any, bytes | None]:
    from core.files.artifact_bytes import download_artifact_bytes as _download_artifact_bytes

    file_bytes = _download_artifact_bytes(file_id, filename, label, user_id=user_id)
    if file_bytes is None:
        return empty, None
    try:
        return parser(file_bytes), file_bytes
    except RuntimeError as e:
        logger.warning("read_artifact: %s failed for %s: %s", label, file_id, e)
        return empty, file_bytes


def _probe_xlsx_sheet_names(file_id: str, filename: str, user_id: Optional[str] = None) -> tuple[list[str], bytes | None]:
    from core.files.content.spreadsheet_parser import parse_xlsx_sheet_names

    return _probe_artifact(file_id, filename, user_id, "read_artifact xlsx", parse_xlsx_sheet_names, [])


async def _resolve_xlsx_text(
    file_id: str, sheet_name: Optional[str], user_id: Optional[str], file_bytes: bytes | None,
) -> str:
    from core.files.artifacts.reader import fetch_parsed_text
    from core.files.content.spreadsheet_parser import parse_xlsx_single_sheet

    if sheet_name:
        if file_bytes is None:
            raise RuntimeError("无法下载文件字节，无法按 sheet 读取")
        return await asyncio.to_thread(parse_xlsx_single_sheet, file_bytes, sheet_name)
    return await asyncio.to_thread(fetch_parsed_text, file_id, user_id=user_id, prefetched_bytes=file_bytes)


def _probe_pptx_slide_count(file_id: str, filename: str, user_id: Optional[str] = None) -> tuple[int, bytes | None]:
    from core.files.content.presentation_parser import parse_pptx_slide_count

    return _probe_artifact(file_id, filename, user_id, "read_artifact pptx", parse_pptx_slide_count, 0)


async def _resolve_pptx_text(
    file_id: str, slide_index: Optional[int], user_id: Optional[str], file_bytes: bytes | None,
) -> str:
    from core.files.artifacts.reader import fetch_parsed_text
    from core.files.content.presentation_parser import parse_pptx_slide

    if slide_index is not None:
        if file_bytes is None:
            raise RuntimeError("无法下载文件字节，无法按 slide_index 读取")
        return await asyncio.to_thread(parse_pptx_slide, file_bytes, slide_index)
    return await asyncio.to_thread(fetch_parsed_text, file_id, user_id=user_id, prefetched_bytes=file_bytes)


def register_read_artifact(toolkit: Toolkit, user_id: Optional[str] = None) -> None:
    """Register the read_artifact tool for on-demand reading of uploaded files."""

    async def read_artifact(
        file_id: str,
        offset: int = 0,
        limit: int = _READ_ARTIFACT_DEFAULT_LIMIT,
        sheet_name: str | None = None,
        slide_index: int | None = None,
    ) -> ToolChunk:
        """读取已上传文件的完整解析文本（按字符分页）。

        ⚠️ 每轮对话每个 file_id **累计最多读 50000 字符**，超出即被拒绝。所以要精准
        取用：xlsx 先看返回的 `sheet_names` 再按 `sheet_name` 读单表，pptx 用
        `slide_index` 读单页，**不要**为"看全表"反复翻页——全表通常远超预算。

        Args:
            file_id (`str`):
                文件 ID（例如 ua_abc123），取自当前对话 [历史已上传文件] 清单或
                当轮附件的 file_id。
            offset (`int`):
                起始字符位置。从 0 开始；结合 next_offset 字段可继续分页。
            limit (`int`):
                本次返回的最大字符数，默认 4000，上限 20000。
            sheet_name (`str`, optional):
                仅 xlsx 有效。指定后只返回该 sheet 的 markdown；不指定则返
                回全部 sheet 拼接。可选值见返回中的 `sheet_names`。
            slide_index (`int`, optional):
                仅 pptx 有效。指定后只返回该页（0 起算）的文本；不指定则返
                回全部页拼接。可选范围 [0, slide_count-1]。

        Returns:
            JSON: 标准字段 {file_id, filename, total_chars, offset,
                  returned_chars, has_more, next_offset, content,
                  read_chars_so_far, budget_remaining}；xlsx 额外含
                  `sheet_names`；pptx 额外含 `slide_count`。
                  失败返回 {error: 原因}。

            ``budget_remaining`` 为 0 时下次调用会被拒绝；如果还需要更多内容，
            请缩小范围，或使用当前已启用的专用文件处理能力。
        """
        from core.files.artifacts.reader import fetch_parsed_text, load_artifact_meta
        from core.llm.constants import MAX_FILE_CONTENT_CHARS
        from core.llm.runtime.turn_state import get_artifact_read_state

        fid = (file_id or "").strip()
        if not fid:
            return resp_json({"error": "file_id 不能为空"})
        if sheet_name is not None and slide_index is not None:
            return resp_json({"error": "sheet_name 与 slide_index 互斥（分别用于 xlsx / pptx）"})

        meta = await asyncio.to_thread(load_artifact_meta, fid, user_id=user_id)
        if meta is None:
            return resp_json({"error": f"文件 {fid} 不存在、已删除，或无权访问"})

        extras: dict = {}
        try:
            if _is_xlsx_meta(meta):
                if slide_index is not None:
                    raise RuntimeError("slide_index 仅对 pptx 文件有效")
                sheet_names, file_bytes = await asyncio.to_thread(
                    _probe_xlsx_sheet_names, fid, meta.get("filename") or "file.xlsx", user_id
                )
                extras["sheet_names"] = sheet_names
                text = await _resolve_xlsx_text(fid, sheet_name, user_id, file_bytes)
            elif _is_pptx_meta(meta):
                if sheet_name is not None:
                    raise RuntimeError("sheet_name 仅对 xlsx 文件有效")
                slide_count, file_bytes = await asyncio.to_thread(
                    _probe_pptx_slide_count, fid, meta.get("filename") or "file.pptx", user_id
                )
                extras["slide_count"] = slide_count
                if slide_index is not None:
                    extras["slide_index"] = slide_index
                text = await _resolve_pptx_text(fid, slide_index, user_id, file_bytes)
            else:
                if sheet_name is not None or slide_index is not None:
                    raise RuntimeError("sheet_name / slide_index 仅对 xlsx / pptx 文件有效")
                text = await asyncio.to_thread(fetch_parsed_text, fid, user_id=user_id)
        except RuntimeError as e:
            return resp_json({"error": str(e), "file_id": fid, "filename": meta.get("filename"), **extras})

        if not text:
            return resp_json({
                "error": meta.get("parse_error") or "文件暂无可读文本内容",
                "filename": meta.get("filename"), "file_id": fid, **extras,
            })

        total = len(text)
        try:
            off = max(0, int(offset))
        except (TypeError, ValueError):
            off = 0
        try:
            lim = int(limit)
        except (TypeError, ValueError):
            lim = _READ_ARTIFACT_DEFAULT_LIMIT
        lim = max(1, min(lim, _READ_ARTIFACT_MAX_LIMIT))

        state = get_artifact_read_state()
        already_read = state.get(fid, 0)
        budget_remaining = max(0, MAX_FILE_CONTENT_CHARS - already_read)
        if budget_remaining <= 0:
            hint = f"该文件本轮已累计读取 {already_read} 字符，达到 {MAX_FILE_CONTENT_CHARS} 字符的单文件读取上限。"
            hint += (
                " 如需处理整张表，请使用当前已启用的专用表格处理能力；不要继续用 read_artifact 翻完整张表。"
                if _is_xlsx_meta(meta)
                else " 如需更多内容，请缩小范围（精准 offset/limit）后再试。"
            )
            return resp_json({
                "error": hint, "file_id": fid, "filename": meta.get("filename"),
                "total_chars": total, "read_chars_so_far": already_read, "budget_remaining": 0,
            })

        content_slice = "" if off >= total else text[off : off + min(lim, budget_remaining)]
        next_offset = total if off >= total else off + len(content_slice)
        state[fid] = already_read + len(content_slice)
        return resp_json({
            "file_id": fid, "filename": meta.get("filename"), "mime_type": meta.get("mime_type"),
            "total_chars": total, "offset": off, "returned_chars": len(content_slice),
            "has_more": next_offset < total, "next_offset": next_offset if next_offset < total else None,
            "content": content_slice, "read_chars_so_far": state[fid],
            "budget_remaining": max(0, MAX_FILE_CONTENT_CHARS - state[fid]),
            **extras,
        })

    toolkit.append(function_tool(read_artifact))
    logger.info("[factory] Registered read_artifact tool (user=%s)", user_id)
