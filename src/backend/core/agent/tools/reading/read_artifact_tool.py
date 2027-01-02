"""read_artifact tool — on-demand paginated reading of uploaded artifacts (xlsx/pptx/text)."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, Hashable, Optional

from agentscope.tool import Toolkit
from agentscope.tool._response import ToolChunk
from core.agent.assembly.tools.definitions import function_tool
from core.agent.constants import MAX_FILE_CONTENT_CHARS
from core.agent.loop.artifact_reads import get_artifact_parse_memo, get_artifact_read_state
from core.agent.tools.results import ToolFailure, answered
from core.workspace.files import artifact_bytes
from core.workspace.files.artifacts import reader
from core.workspace.files.content.parsers.presentation_parser import (
    parse_pptx_slide,
    parse_pptx_slide_count,
)
from core.workspace.files.content.parsers.spreadsheet_parser import (
    parse_xlsx_sheet_names,
    parse_xlsx_single_sheet,
)

logger = logging.getLogger(__name__)

_READ_ARTIFACT_DEFAULT_LIMIT = 4000
_READ_ARTIFACT_MAX_LIMIT = 20000


def _is_xlsx_meta(meta: dict) -> bool:
    return "spreadsheetml.sheet" in (meta.get("mime_type") or "").lower() or (
        meta.get("filename") or ""
    ).lower().endswith(".xlsx")


def _is_pptx_meta(meta: dict) -> bool:
    return "presentationml.presentation" in (meta.get("mime_type") or "").lower() or (
        meta.get("filename") or ""
    ).lower().endswith(".pptx")


@dataclass(frozen=True)
class _Part:
    """The one sheet or slide a call asked for; neither means the whole file."""

    sheet_name: str | None = None
    slide_index: int | None = None


@dataclass(frozen=True)
class _OfficeKind:
    """How one office format is probed and read in parts."""

    label: str
    default_name: str
    probe: Callable[[bytes], Any]  # the sheet names, or the number of slides
    empty: Any  # the probe's answer when the file cannot be read
    part: Callable[[bytes, Any], str]
    no_bytes: str


_XLSX = _OfficeKind(
    "read_artifact xlsx",
    "file.xlsx",
    parse_xlsx_sheet_names,
    [],
    parse_xlsx_single_sheet,
    "无法下载文件字节，无法按 sheet 读取",
)
_PPTX = _OfficeKind(
    "read_artifact pptx",
    "file.pptx",
    parse_pptx_slide_count,
    0,
    parse_pptx_slide,
    "无法下载文件字节，无法按 slide_index 读取",
)


class _OfficeFile:
    """One office file as read in this turn: each version is downloaded and parsed once.

    Every method blocks. ``memo`` outlives the call, so the next page finds the probe and the
    part it continues; the bytes themselves live only as long as this object.
    """

    def __init__(
        self,
        kind: _OfficeKind,
        file_id: str,
        filename: str,
        user_id: Optional[str],
        memo: Dict[Hashable, Any],
    ) -> None:
        self.kind, self.file_id, self.filename, self.user_id = kind, file_id, filename, user_id
        self.identity = reader.content_identity(file_id)
        self.memo = memo if self.identity is not None else {}
        self._bytes: Optional[bytes] = None
        self._downloaded = False

    def _content(self) -> Optional[bytes]:
        if not self._downloaded:
            self._bytes = artifact_bytes.download_artifact_bytes(
                self.file_id,
                self.filename or self.kind.default_name,
                self.kind.label,
                user_id=self.user_id,
            )
            self._downloaded = True
        return self._bytes

    def outline(self) -> Any:
        """The sheet names or slide count; empty when the file cannot be read."""
        key = (self.identity, "outline")
        if key in self.memo:
            return self.memo[key]
        content = self._content()
        if content is None:
            return self.kind.empty
        try:
            found = self.kind.probe(content)
        except RuntimeError as e:
            logger.warning("read_artifact: %s failed for %s: %s", self.kind.label, self.file_id, e)
            return self.kind.empty
        self.memo[key] = found
        return found

    def text(self, part: Any) -> str:
        """One sheet or slide, or with None the whole file's parsed text."""
        if part is None:
            return reader.fetch_parsed_text(
                self.file_id, user_id=self.user_id, prefetched_bytes=self._bytes
            )
        key = (self.identity, "part", part)
        if key not in self.memo:
            content = self._content()
            if content is None:
                raise RuntimeError(self.kind.no_bytes)
            self.memo[key] = self.kind.part(content, part)
        return self.memo[key]


async def _parsed_text(
    meta: dict,
    file_id: str,
    user_id: Optional[str],
    part: _Part,
    outline: dict[str, Any],
) -> str:
    """The text the call asked for; ``outline`` receives the sheet names or slide count.

    Raises RuntimeError with the message for the model when it cannot be read that way.
    """

    async def office(kind: _OfficeKind, key: str, selected: Any) -> str:
        file = await asyncio.to_thread(
            _OfficeFile, kind, file_id, meta.get("filename"), user_id, get_artifact_parse_memo()
        )
        outline[key] = await asyncio.to_thread(file.outline)
        if kind is _PPTX and selected is not None:
            outline["slide_index"] = selected
        return await asyncio.to_thread(file.text, selected)

    if _is_xlsx_meta(meta):
        if part.slide_index is not None:
            raise RuntimeError("slide_index 仅对 pptx 文件有效")
        return await office(_XLSX, "sheet_names", part.sheet_name or None)
    if _is_pptx_meta(meta):
        if part.sheet_name is not None:
            raise RuntimeError("sheet_name 仅对 xlsx 文件有效")
        return await office(_PPTX, "slide_count", part.slide_index)
    if part.sheet_name is not None or part.slide_index is not None:
        raise RuntimeError("sheet_name / slide_index 仅对 xlsx / pptx 文件有效")
    return await asyncio.to_thread(reader.fetch_parsed_text, file_id, user_id=user_id)


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _budget_spent_hint(meta: dict, already_read: int) -> str:
    hint = f"该文件本轮已累计读取 {already_read} 字符，达到 {MAX_FILE_CONTENT_CHARS} 字符的单文件读取上限。"
    if _is_xlsx_meta(meta):
        return (
            hint
            + " 如需处理整张表，请使用当前已启用的专用表格处理能力；不要继续用 read_artifact 翻完整张表。"
        )
    return hint + " 如需更多内容，请缩小范围（精准 offset/limit）后再试。"


async def read_artifact_page(
    user_id: Optional[str],
    file_id: str,
    *,
    offset: int = 0,
    limit: int = _READ_ARTIFACT_DEFAULT_LIMIT,
    sheet_name: str | None = None,
    slide_index: int | None = None,
) -> dict[str, Any]:
    """One page of a file's parsed text, counted against the turn's budget for that file."""
    fid = (file_id or "").strip()
    if not fid:
        raise ToolFailure("file_id 不能为空")
    if sheet_name is not None and slide_index is not None:
        raise ToolFailure("sheet_name 与 slide_index 互斥（分别用于 xlsx / pptx）")
    meta = await asyncio.to_thread(reader.load_artifact_meta, fid, user_id=user_id)
    if meta is None:
        raise ToolFailure(f"文件 {fid} 不存在、已删除，或无权访问")

    filename, outline = meta.get("filename"), {}
    try:
        text = await _parsed_text(meta, fid, user_id, _Part(sheet_name, slide_index), outline)
    except RuntimeError as exc:
        raise ToolFailure(str(exc), file_id=fid, filename=filename, **outline) from exc
    if not text:
        raise ToolFailure(
            meta.get("parse_error") or "文件暂无可读文本内容",
            filename=filename,
            file_id=fid,
            **outline,
        )

    total, read_so_far = len(text), get_artifact_read_state()
    already_read = read_so_far.get(fid, 0)
    budget = MAX_FILE_CONTENT_CHARS - already_read
    if budget <= 0:
        raise ToolFailure(
            _budget_spent_hint(meta, already_read),
            file_id=fid,
            filename=filename,
            total_chars=total,
            read_chars_so_far=already_read,
            budget_remaining=0,
        )
    start = max(0, _as_int(offset, 0))
    wanted = _as_int(limit, _READ_ARTIFACT_DEFAULT_LIMIT)
    wanted = max(1, min(wanted, _READ_ARTIFACT_MAX_LIMIT))
    content = text[start : start + min(wanted, budget)]
    end = start + len(content)
    read_so_far[fid] = already_read + len(content)
    return {
        "file_id": fid,
        "filename": filename,
        "mime_type": meta.get("mime_type"),
        "total_chars": total,
        "offset": start,
        "returned_chars": len(content),
        "has_more": end < total,
        "next_offset": end if end < total else None,
        "content": content,
        "read_chars_so_far": read_so_far[fid],
        "budget_remaining": max(0, MAX_FILE_CONTENT_CHARS - read_so_far[fid]),
        **outline,
    }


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
        page = read_artifact_page(
            user_id,
            file_id,
            offset=offset,
            limit=limit,
            sheet_name=sheet_name,
            slide_index=slide_index,
        )
        return await answered(page)

    toolkit.append(function_tool(read_artifact))
    logger.info("[factory] Registered read_artifact tool (user=%s)", user_id)
