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

from core.workspace.files.content.parsers.presentation_parser import parse_pptx
from core.agent.assembly.tools.definitions import ToolAssembly
from core.agent.tools.reading.read_artifact_tool import register_read_artifact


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
            stack.enter_context(patch("core.workspace.files.artifacts.reader.load_artifact_meta", return_value=meta))
        if parsed_text is not None:
            stack.enter_context(patch("core.workspace.files.artifacts.reader.fetch_parsed_text", return_value=parsed_text))
        if file_bytes is not None:
            stack.enter_context(patch("core.workspace.files.artifact_bytes.download_artifact_bytes", return_value=file_bytes))
        resp = await func(**kwargs)
    block = resp.content[0]
    return json.loads(block["text"] if isinstance(block, dict) else block.text)


def test_parse_pptx_emits_one_section_per_slide():
    md = parse_pptx(_make_three_slide_pptx())
    assert md.count("## Slide ") == 3 and all(w in md for w in ("Hello", "World", "Goodbye"))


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


@pytest.fixture
def stored(monkeypatch):
    """A workbook in storage whose downloads are counted; ``stored["key"]`` names its version."""
    from core.agent.loop.artifact_reads import reset_artifact_read_state

    state = {"key": "k1", "bytes": _make_two_sheet_xlsx(), "downloads": 0}

    def download(*_args, **_kwargs):
        state["downloads"] += 1
        return state["bytes"]

    monkeypatch.setattr("core.workspace.files.artifacts.reader.content_identity", lambda _fid: state["key"] and (state["key"], None))
    monkeypatch.setattr("core.workspace.files.artifact_bytes.download_artifact_bytes", download)
    reset_artifact_read_state()
    yield state
    reset_artifact_read_state()


_XLSX = {"filename": "two.xlsx", "mime_type": ""}


async def _beta(tool, offset=0):
    return await _call(tool, meta=_XLSX, file_id="ua_xlsx", sheet_name="Beta", offset=offset, limit=10)


async def test_paging_through_a_sheet_downloads_the_file_once(registered_tool, stored):
    pages = [await _beta(registered_tool, offset) for offset in (0, 10, 20)]
    assert stored["downloads"] == 1 and all(p["sheet_names"] == ["Alpha", "Beta"] for p in pages)
    stored["key"] = None  # a file whose version cannot be told is read again every time
    assert [(await _beta(registered_tool, offset))["content"] for offset in (0, 10, 20)] == [p["content"] for p in pages]
    assert stored["downloads"] == 4


async def test_a_changed_file_is_read_again_within_the_turn(registered_tool, stored):
    await _beta(registered_tool)
    workbook = openpyxl.Workbook()
    workbook.active.title = "Beta"
    workbook.active.append(["rewritten"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    stored.update(key="k2", bytes=buffer.getvalue())
    out = await _call(registered_tool, meta=_XLSX, file_id="ua_xlsx", sheet_name="Beta", limit=2000)
    assert "rewritten" in out["content"] and out["sheet_names"] == ["Beta"]
