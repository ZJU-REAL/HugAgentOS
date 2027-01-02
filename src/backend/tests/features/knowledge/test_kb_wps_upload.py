"""Knowledge-base uploads accept WPS Office files (.wps / .et / .dps).

They are parsed through LibreOffice.
"""
from __future__ import annotations

import subprocess

import pytest

from core.workspace.files.content.file_validation import validate_kb_file
from core.foundation.infra.exceptions import InvalidFileTypeError
from core.workspace.files.content.office import find_libreoffice_binary
from features.knowledge.constants import MIME_TO_SUFFIX
from features.knowledge.parser_extract import extract_text_with_assets

OLE_HEADER = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"


@pytest.mark.parametrize("ext", [".wps", ".et", ".dps"])
def test_wps_office_upload_is_accepted_and_routed_by_extension(ext):
    got_ext, mime = validate_kb_file(f"报告{ext.upper()}", OLE_HEADER + b"\x00" * 64)

    assert got_ext == ext
    assert MIME_TO_SUFFIX[mime] == ext


def test_wps_upload_with_a_foreign_body_is_rejected():
    with pytest.raises(InvalidFileTypeError):
        validate_kb_file("fake.wps", b"%PDF-1.7 not a word file")


@pytest.mark.skipif(not find_libreoffice_binary(), reason="needs LibreOffice")
def test_et_workbook_is_extracted_into_a_table(tmp_path):
    source = tmp_path / "book.csv"
    source.write_text("姓名,部门\n张三,财务处\n", encoding="utf-8")
    # An .et file is the legacy .xls binary format under another name.
    subprocess.run(
        [find_libreoffice_binary(), "--headless", "--convert-to", "xls", "--outdir", str(tmp_path), str(source)],
        check=True,
        capture_output=True,
    )
    data = source.with_suffix(".xls").read_bytes()
    _, mime = validate_kb_file("book.et", data)
    paragraphs, _ = extract_text_with_assets(data, mime, with_assets=False)
    text = "\n".join(p["text"] for p in paragraphs)

    assert "张三" in text and "财务处" in text




