"""Knowledge-base uploads accept WPS Office files (.wps / .et / .dps).

They are parsed through LibreOffice; these tests pin the upload allowlist, the
MIME -> parser routing and the real extraction for each format.
"""
from __future__ import annotations

import shutil
import subprocess

import pytest

from core.files.content.file_validation import validate_kb_file
from core.infra.exceptions import InvalidFileTypeError
from core.files.content.office import find_libreoffice_binary, find_pandoc_binary
from features.knowledge import kb_parser_state

OLE_HEADER = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"


@pytest.mark.parametrize("ext", [".wps", ".et", ".dps"])
def test_wps_office_upload_is_accepted_and_routed_by_extension(ext):
    got_ext, mime = validate_kb_file(f"报告{ext.upper()}", OLE_HEADER + b"\x00" * 64)

    assert got_ext == ext
    assert kb_parser_state.MIME_TO_SUFFIX[mime] == ext


def test_wps_upload_with_a_foreign_body_is_rejected():
    with pytest.raises(InvalidFileTypeError):
        validate_kb_file("fake.wps", b"%PDF-1.7 not a word file")


needs_office = pytest.mark.skipif(
    not (find_libreoffice_binary() and find_pandoc_binary()),
    reason="needs LibreOffice and pandoc",
)


def _legacy_copy(tmp_path, source, legacy_ext, wps_ext):
    """Save ``source`` in the legacy binary format WPS Office uses, named ``wps_ext``."""
    subprocess.run(
        [find_libreoffice_binary(), "--headless", "--convert-to", legacy_ext, "--outdir", str(tmp_path), str(source)],
        check=True,
        capture_output=True,
    )
    target = tmp_path / f"wps{wps_ext}"
    shutil.copy(source.with_suffix(f".{legacy_ext}"), target)
    return target.read_bytes()


def _extract(name, data):
    from features.knowledge.parser_extract import extract_text

    _, mime = validate_kb_file(name, data)
    return "\n".join(p["text"] for p in extract_text(data, mime))


@needs_office
def test_et_workbook_is_extracted_into_a_table(tmp_path):
    source = tmp_path / "book.csv"
    source.write_text("姓名,部门\n张三,财务处\n", encoding="utf-8")
    text = _extract("book.et", _legacy_copy(tmp_path, source, "xls", ".et"))

    assert "张三" in text and "财务处" in text


@needs_office
def test_dps_presentation_is_extracted_per_slide(tmp_path):
    md = tmp_path / "deck.md"
    md.write_text("# 第一页标题\n\n汇报要点甲\n", encoding="utf-8")
    source = tmp_path / "deck.pptx"
    subprocess.run([find_pandoc_binary(), str(md), "-o", str(source)], check=True)
    text = _extract("deck.dps", _legacy_copy(tmp_path, source, "ppt", ".dps"))

    assert "第一页标题" in text and "汇报要点甲" in text


@needs_office
def test_wps_document_is_extracted_into_paragraphs(tmp_path):
    md = tmp_path / "a.md"
    md.write_text("# 测试标题\n\nWPS 正文第二段。\n", encoding="utf-8")
    source = tmp_path / "a.docx"
    subprocess.run([find_pandoc_binary(), str(md), "-o", str(source)], check=True)
    text = _extract("a.wps", _legacy_copy(tmp_path, source, "doc", ".wps"))

    assert "测试标题" in text and "WPS 正文第二段。" in text
