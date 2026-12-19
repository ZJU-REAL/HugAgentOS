"""Tests for read_artifact's xlsx-by-sheet and pptx-by-slide enhancements."""

from __future__ import annotations

import io
import json
from contextlib import ExitStack
from typing import Any, Dict
from unittest.mock import patch

import openpyxl
import pytest
from pptx import Presentation

from core.files.content.presentation_parser import parse_pptx, parse_pptx_slide, parse_pptx_slide_count
from core.files.content.spreadsheet_parser import parse_xlsx_sheet_names, parse_xlsx_single_sheet
from core.llm.factory.tools.definitions import ToolAssembly
from core.llm.tools.read_artifact_tool import _is_pptx_meta, _is_xlsx_meta, register_read_artifact


def _make_two_sheet_xlsx() -> bytes:
    wb = openpyxl.Workbook()
    s1 = wb.active
    s1.title = "Alpha"
    for row in (["name", "score"], ["a", 1], ["b", 2]):
        s1.append(row)
    s2 = wb.create_sheet("Beta")
    for row in (["city", "pop"], ["x", 100]):
        s2.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_three_slide_pptx() -> bytes:
    p = Presentation()
    for title in ("Hello", "World", "Goodbye"):
        p.slides.add_slide(p.slide_layouts[5]).shapes.title.text = title
    buf = io.BytesIO()
    p.save(buf)
    return buf.getvalue()


@pytest.fixture
def registered_tool():
    c = ToolAssembly()
    register_read_artifact(c, user_id="u1")
    return next(t for t in c if t.name == "read_artifact")._func


async def _call(func, *, meta=None, patch_meta=False, file_bytes=None, parsed_text=None, **kwargs) -> Dict[str, Any]:
    with ExitStack() as stack:
        if patch_meta or meta is not None:
            stack.enter_context(patch("core.files.artifacts.reader.load_artifact_meta", return_value=meta))
        if parsed_text is not None:
            stack.enter_context(patch("core.files.artifacts.reader.fetch_parsed_text", return_value=parsed_text))
        if file_bytes is not None:
            stack.enter_context(patch("core.files.artifact_bytes.download_artifact_bytes", return_value=file_bytes))
        resp = await func(**kwargs)
    block = resp.content[0]
    return json.loads(block["text"] if isinstance(block, dict) else block.text)


def test_parse_xlsx_sheet_names_returns_workbook_order():
    assert parse_xlsx_sheet_names(_make_two_sheet_xlsx()) == ["Alpha", "Beta"]


def test_parse_xlsx_single_sheet_returns_only_that_sheet():
    md = parse_xlsx_single_sheet(_make_two_sheet_xlsx(), "Beta")
    assert "city" in md and "pop" in md and "100" in md
    assert ("Alpha" not in md or "Sheet: Beta" in md) and "score" not in md


def test_parse_xlsx_single_sheet_missing_raises():
    with pytest.raises(RuntimeError, match="sheet 不存在"):
        parse_xlsx_single_sheet(_make_two_sheet_xlsx(), "NonExistent")


def test_parse_pptx_emits_one_section_per_slide():
    md = parse_pptx(_make_three_slide_pptx())
    assert md.count("## Slide ") == 3 and all(w in md for w in ("Hello", "World", "Goodbye"))


def test_parse_pptx_slide_count_returns_int():
    assert parse_pptx_slide_count(_make_three_slide_pptx()) == 3


def test_parse_pptx_slide_extracts_single_slide():
    text = parse_pptx_slide(_make_three_slide_pptx(), 1)
    assert "World" in text and "Hello" not in text and "Goodbye" not in text


def test_parse_pptx_slide_out_of_range_raises():
    with pytest.raises(RuntimeError, match="越界"):
        parse_pptx_slide(_make_three_slide_pptx(), 10)


@pytest.mark.parametrize(
    ("detector", "positives", "negatives"),
    [
        pytest.param(
            _is_xlsx_meta,
            [{"mime_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}, {"filename": "report.xlsx"}, {"filename": "REPORT.XLSX"}],
            [{"filename": "doc.pdf"}, {}],
            id="xlsx",
        ),
        pytest.param(
            _is_pptx_meta,
            [{"mime_type": "application/vnd.openxmlformats-officedocument.presentationml.presentation"}, {"filename": "deck.pptx"}, {"filename": "DECK.PPTX"}],
            [{"filename": "notes.docx"}],
            id="pptx",
        ),
    ],
)
def test_office_meta_detection(detector, positives, negatives):
    assert all(detector(m) for m in positives) and not any(detector(m) for m in negatives)


@pytest.mark.parametrize(
    ("patch_meta", "meta", "bytes_fn", "call_kw", "err_token", "extra"),
    [
        pytest.param(False, None, None, {"file_id": "ua_x", "sheet_name": "S1", "slide_index": 0}, "互斥", {}, id="mutual_exclusion"),
        pytest.param(True, None, None, {"file_id": "ua_missing"}, "不存在", {}, id="missing_artifact"),
        pytest.param(True, {"filename": "two.xlsx", "mime_type": ""}, _make_two_sheet_xlsx, {"file_id": "ua_xlsx", "sheet_name": "Gamma"}, "Gamma", {"sheet_names": ["Alpha", "Beta"]}, id="xlsx_unknown_sheet"),
        pytest.param(True, {"filename": "deck.pptx", "mime_type": ""}, _make_three_slide_pptx, {"file_id": "ua_pptx", "slide_index": 99}, "越界", {"slide_count": 3}, id="pptx_slide_out_of_range"),
        pytest.param(True, {"filename": "doc.pdf", "mime_type": "application/pdf"}, None, {"file_id": "ua_pdf", "sheet_name": "Sheet1"}, "xlsx", {}, id="non_office_with_sheet_param"),
    ],
)
async def test_read_artifact_office_validation_errors(registered_tool, patch_meta, meta, bytes_fn, call_kw, err_token, extra):
    out = await _call(registered_tool, patch_meta=patch_meta, meta=meta, file_bytes=bytes_fn() if bytes_fn else None, **call_kw)
    assert "error" in out and err_token in out["error"]
    assert all(out.get(k) == v for k, v in extra.items())


async def test_xlsx_default_call_includes_sheet_names(registered_tool):
    meta = {"filename": "two.xlsx", "mime_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
    out = await _call(registered_tool, meta=meta, file_bytes=_make_two_sheet_xlsx(), parsed_text="full concatenated md", file_id="ua_xlsx")
    assert out.get("sheet_names") == ["Alpha", "Beta"] and out["content"] == "full concatenated md"


async def test_xlsx_with_sheet_name_returns_only_that_sheet(registered_tool):
    out = await _call(registered_tool, meta={"filename": "two.xlsx", "mime_type": ""}, file_bytes=_make_two_sheet_xlsx(), file_id="ua_xlsx", sheet_name="Beta", limit=20000)
    assert out.get("sheet_names") == ["Alpha", "Beta"] and "city" in out["content"] and "score" not in out["content"]


async def test_pptx_default_returns_full_deck_with_slide_count(registered_tool):
    out = await _call(registered_tool, meta={"filename": "deck.pptx", "mime_type": ""}, file_bytes=_make_three_slide_pptx(), parsed_text="full deck text", file_id="ua_pptx", limit=20000)
    assert (out["content"], out["slide_count"]) == ("full deck text", 3)


async def test_pptx_with_slide_index_extracts_only_that_slide(registered_tool):
    out = await _call(registered_tool, meta={"filename": "deck.pptx", "mime_type": ""}, file_bytes=_make_three_slide_pptx(), file_id="ua_pptx", slide_index=1, limit=2000)
    assert "World" in out["content"] and "Hello" not in out["content"] and (out["slide_count"], out["slide_index"]) == (3, 1)
