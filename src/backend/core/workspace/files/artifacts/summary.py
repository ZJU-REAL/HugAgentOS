"""Type-aware summary builder for uploaded artifacts."""

from __future__ import annotations

import csv
import io
import logging
import os

from core.foundation.infra.failures import record_best_effort_failure
from core.workspace.files.content.parsers.file_parser import parse_file

logger = logging.getLogger(__name__)

_MAX_SUMMARY_CHARS = 1000
_CODE_EXTS = {
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".java",
    ".go",
    ".rs",
    ".c",
    ".cpp",
    ".h",
    ".hpp",
    ".cs",
    ".rb",
    ".php",
    ".sh",
    ".sql",
    ".yaml",
    ".yml",
    ".json",
    ".xml",
    ".html",
    ".css",
    ".vue",
}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
_TEXT_DOC_EXTS = {".pdf", ".docx", ".doc", ".wps", ".txt"}


def build_summary_from_text(text: str, filename: str, mime_type: str = "") -> str:
    """Derive a bounded summary from already-parsed text."""
    if not text or not text.strip():
        return _summary_generic_from_meta(filename, mime_type)
    text = text.strip()
    ext, mime = os.path.splitext(filename.lower())[1], (mime_type or "").lower()
    try:
        if ext == ".md" or ext in _CODE_EXTS:
            return _cap(_head_lines_text(text, 30))
        if ext == ".csv":
            return _cap(_head_lines_text(text, 6))
        if ext in {".xlsx", ".xls"} or mime.endswith("spreadsheetml.sheet"):
            return _cap(_truncate_preserving_sheet_headers(text, 800))
        return _cap(text[:500].rstrip() + f"\n（共 {len(text):,} 字）")
    except Exception as e:
        logger.warning("build_summary_from_text failed for %s: %s", filename, e)
        return _summary_generic_from_meta(filename, mime_type)


def _head_lines_text(text: str, limit: int) -> str:
    lines = text.splitlines()
    return "\n".join(lines[:limit]) + f"\n（共 {len(lines)} 行）"


def _truncate_preserving_sheet_headers(text: str, budget: int) -> str:
    if len(text) <= budget:
        return text
    snippet = text[:budget]
    last_sheet = snippet.rfind("### Sheet")
    if last_sheet > 0:
        tail = text[last_sheet:]
        return (
            text[:last_sheet]
            + tail[: min(len(tail), max(400, budget - last_sheet))]
            + "\n…（更多 sheet/行 未展示）"
        )
    return snippet.rstrip() + "\n…"


def _summary_generic_from_meta(filename: str, mime_type: str) -> str:
    return f"{filename} · {mime_type or '未知类型'}"


def _cap(s: str) -> str:
    return s[:_MAX_SUMMARY_CHARS] + "…" if len(s) > _MAX_SUMMARY_CHARS else s


def build_summary(file_bytes: bytes, filename: str, mime_type: str = "") -> str:
    """Dispatch to the type-specific summary generator; never raises."""
    try:
        ext, mime = os.path.splitext(filename.lower())[1], (mime_type or "").lower()
        if mime.startswith("image/") or ext in _IMAGE_EXTS:
            out = _summary_image(file_bytes, filename, mime)
        elif ext in {".xlsx", ".xls"}:
            out = _summary_xlsx(file_bytes, filename)
        elif ext == ".csv":
            out = _summary_csv(file_bytes, filename)
        elif ext == ".pptx":
            out = _summary_pptx(file_bytes, filename)
        elif ext == ".md" or ext in _CODE_EXTS:
            out = _summary_head_lines(file_bytes)
        elif ext in _TEXT_DOC_EXTS:
            out = _summary_text_document(file_bytes, filename)
        else:
            out = _summary_generic(file_bytes, filename, mime)
    except Exception as e:
        logger.warning("build_summary failed for %s: %s", filename, e)
        out = _summary_generic(file_bytes, filename, mime_type)
    return _cap(out)


def _summary_text_document(file_bytes: bytes, filename: str) -> str:
    text = parse_file(file_bytes, filename) or ""
    if not text:
        return _summary_generic(file_bytes, filename, "")
    total = len(text)
    suffix = f"\n（共 {total:,} 字）" if total > 500 else f"\n（共 {total} 字）"
    return text[:500].rstrip() + suffix


def _summary_head_lines(file_bytes: bytes) -> str:
    return _head_lines_text(_decode_bytes(file_bytes), 30)


def _summary_xlsx(file_bytes: bytes, filename: str) -> str:
    if os.path.splitext(filename.lower())[1] == ".xls":
        return _summary_text_document(file_bytes, filename)
    try:
        from openpyxl import load_workbook
    except ImportError:
        return _summary_text_document(file_bytes, filename)
    try:
        wb = load_workbook(io.BytesIO(file_bytes), read_only=True, data_only=True)
        sheets = wb.sheetnames
        parts = [f"Excel 工作簿（共 {len(sheets)} 个 sheet）："]
        total_len = len(parts[0])
        for sheet_name in sheets:
            if total_len > 800:
                parts.append(f"（还有 {len(sheets) - (len(parts) - 1)} 个 sheet 未展示）")
                break
            sheet_part = _summarize_one_sheet(sheet_name, wb[sheet_name])
            parts.append(sheet_part)
            total_len += len(sheet_part)
        wb.close()
        return "\n".join(parts)
    except Exception as e:
        logger.warning("openpyxl summary failed for %s: %s", filename, e)
        return _summary_text_document(file_bytes, filename)


def _summarize_one_sheet(sheet_name: str, ws) -> str:
    rows = [r for r in ws.iter_rows(max_row=4, values_only=True) if r is not None]
    if not rows:
        return f"- Sheet「{sheet_name}」: 空"

    def _cell(v):
        if v is None:
            return ""
        s = str(v).strip()
        return s if len(s) <= 30 else s[:30] + "…"

    lines = [f"- Sheet「{sheet_name}」"]
    if header := " | ".join(_cell(v) for v in rows[0]):
        lines.append(f"  表头: {header}")
    for r in rows[1:4]:
        dl = " | ".join(_cell(v) for v in r)
        if dl.strip(" |"):
            lines.append(f"  数据: {dl}")
    return "\n".join(lines)


def _summary_csv(file_bytes: bytes, filename: str) -> str:
    rows = [row for i, row in zip(range(6), csv.reader(io.StringIO(_decode_bytes(file_bytes))))]
    if not rows:
        return f"CSV 文件「{filename}」: 空"
    parts = [f"CSV 文件「{filename}」", f"列名: {' | '.join(rows[0][:10])}"]
    parts.extend("数据: " + " | ".join(c[:30] for c in r[:10]) for r in rows[1:])
    return "\n".join(parts)


def _summary_pptx(file_bytes: bytes, filename: str) -> str:
    pptx_mime = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    try:
        from pptx import Presentation  # type: ignore
    except ImportError:
        return _summary_generic(file_bytes, filename, pptx_mime)
    try:
        slides = list(Presentation(io.BytesIO(file_bytes)).slides)
        titles: list[str] = []
        for i, slide in enumerate(slides[:20]):
            title = ""
            try:
                if slide.shapes.title is not None:
                    title = (slide.shapes.title.text or "").strip()
            except Exception as fallback_error:
                record_best_effort_failure(
                    "core.workspace.files.artifacts.summary:_summary_pptx", fallback_error
                )
            titles.append(f"  第 {i+1} 页: {(title or '（无标题）')[:60]}")
        parts = [f"PPTX 演示文稿（共 {len(slides)} 页）:", *titles]
        if len(slides) > 20:
            parts.append(f"  （后续 {len(slides) - 20} 页未展示）")
        return "\n".join(parts)
    except Exception as e:
        logger.warning("pptx summary failed for %s: %s", filename, e)
        return _summary_generic(file_bytes, filename, pptx_mime)


def _summary_image(file_bytes: bytes, filename: str, mime: str) -> str:
    size_kb, mime_label = max(1, len(file_bytes) // 1024), mime or "image/*"
    try:
        from PIL import Image  # type: ignore

        w, h = Image.open(io.BytesIO(file_bytes)).size
        return f"[图片] {filename} · {mime_label} · {w}×{h}px · {size_kb}KB"
    except Exception:
        return f"[图片] {filename} · {mime_label} · {size_kb}KB"


def _summary_generic(file_bytes: bytes, filename: str, mime: str) -> str:
    return f"{filename} · {mime or '未知类型'} · {max(1, len(file_bytes) // 1024)}KB"


def _decode_bytes(file_bytes: bytes) -> str:
    for enc in ("utf-8", "gbk", "utf-16"):
        try:
            return file_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return file_bytes.decode("utf-8", errors="replace")
