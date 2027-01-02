"""Zeros and falses in a workbook reach the reader; only missing cells are blank."""

import io

import openpyxl
from core.workspace.files.content.parsers.spreadsheet_parser import parse_xlsx


def test_zero_and_false_are_values():
    book = openpyxl.Workbook()
    book.active.append(["name", "count", "share", "done", "note"])
    book.active.append(["a", 0, 0.0, False, None])
    data = io.BytesIO()
    book.save(data)
    row = parse_xlsx(data.getvalue()).splitlines()[-1]
    assert [cell.strip() for cell in row.strip("|").split("|")] == ["a", "0", "0", "False", ""]
