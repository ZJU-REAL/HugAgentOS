"""Parse XLSX files into markdown tables and bounded previews."""
from __future__ import annotations
import csv
import io
from core.workspace.files.content.office import convert_with_libreoffice
from core.workspace.files.content.parsers import text_parser


def rows_to_markdown(header: list[str], data_rows: list[list[str]],
                      sheet_title: str | None = None) -> str:
    """Convert header + data rows into a markdown table string."""
    lines: list[str] = []
    if sheet_title:
        lines.append(f"## Sheet: {sheet_title}")
        lines.append("")
    lines.append("| " + " | ".join(header) + " |")
    lines.append("|" + "|".join("---" for _ in header) + "|")
    for row in data_rows:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def open_xlsx(file_bytes: bytes):
    """Open a workbook in read-only mode; raise RuntimeError with a Chinese
    install hint if openpyxl is missing."""
    try:
        import openpyxl
    except ImportError:
        raise RuntimeError("openpyxl 未安装，无法解析 XLSX 文件（pip install openpyxl）")
    return openpyxl.load_workbook(io.BytesIO(file_bytes), read_only=True, data_only=True)


def _cell_text(value) -> str:
    """A cell as text; only a missing value is blank (0 and False are values)."""
    return "" if value is None else str(value)


def xlsx_sheet_to_markdown(sheet) -> str | None:
    """Render one openpyxl sheet to a markdown table, or None if empty.
    Returns None (not raise) so callers can decide whether emptiness is an
    error (single-sheet mode) or just a skip (whole-workbook mode)."""
    rows = list(sheet.iter_rows(values_only=True))
    if not rows:
        return None
    header = [_cell_text(c) for c in rows[0]]
    data_rows = [
        [_cell_text(c) for c in row]
        for row in rows[1:]
        if not all(c is None for c in row)
    ]
    return rows_to_markdown(header, data_rows, sheet.title)


def parse_xlsx(file_bytes: bytes) -> str:
    """Parse XLSX bytes → markdown tables (one per sheet)."""
    wb = open_xlsx(file_bytes)
    try:
        sections = [md for sheet in wb.worksheets if (md := xlsx_sheet_to_markdown(sheet))]
    finally:
        wb.close()
    if not sections:
        raise RuntimeError("XLSX 文件无有效数据")
    return "\n\n".join(sections)


def parse_xlsx_sheet_names(file_bytes: bytes) -> list[str]:
    """Return the list of sheet names in workbook order. Cheap probe: does
    not iterate any rows, just reads workbook structure."""
    wb = open_xlsx(file_bytes)
    try:
        return list(wb.sheetnames)
    finally:
        wb.close()


def parse_xlsx_single_sheet(file_bytes: bytes, sheet_name: str) -> str:
    """Parse only the named sheet → markdown table. Raises RuntimeError if
    the sheet does not exist or is empty."""
    wb = open_xlsx(file_bytes)
    try:
        if sheet_name not in wb.sheetnames:
            raise RuntimeError(
                f"sheet 不存在: '{sheet_name}'。可选 sheet: {wb.sheetnames}"
            )
        md = xlsx_sheet_to_markdown(wb[sheet_name])
        if md is None:
            raise RuntimeError(f"sheet '{sheet_name}' 无数据")
        return md
    finally:
        wb.close()


def parse_xls(file_bytes: bytes, suffix: str = ".xls") -> str:
    """Parse legacy XLS (or WPS .et) bytes → markdown tables.

    Tries xlrd when installed; falls back to LibreOffice → XLSX → openpyxl.
    """
    return _parse_with_xlrd(file_bytes) or parse_xlsx(convert_xls_to_xlsx(file_bytes, suffix))


def _parse_with_xlrd(file_bytes: bytes) -> str | None:
    """Markdown tables via xlrd, or None when xlrd is missing or cannot read the file."""
    try:
        import xlrd
        wb = xlrd.open_workbook(file_contents=file_bytes)
    except ImportError:
        return None
    except xlrd.XLRDError:
        return None  # e.g. a WPS .et workbook xlrd cannot read; LibreOffice still can
    sections: list[str] = []
    for sheet in wb.sheets():
        if sheet.nrows == 0:
            continue
        header = [_cell_text(sheet.cell_value(0, c)) for c in range(sheet.ncols)]
        data_rows = []
        for r in range(1, sheet.nrows):
            row = [_cell_text(sheet.cell_value(r, c)) for c in range(sheet.ncols)]
            if all(v == "" for v in row):
                continue
            data_rows.append(row)
        sections.append(rows_to_markdown(header, data_rows, sheet.name))
    if not sections:
        raise RuntimeError("XLS 文件无有效数据")
    return "\n\n".join(sections)


def convert_xls_to_xlsx(file_bytes: bytes, suffix: str = ".xls") -> bytes:
    """Use LibreOffice headless to convert XLS → XLSX."""
    return convert_with_libreoffice(file_bytes, suffix, "xlsx", label="XLS")


def parse_csv(file_bytes: bytes) -> str:
    """Parse CSV bytes → markdown table."""
    text = text_parser.parse_txt(file_bytes)

    try:
        dialect = csv.Sniffer().sniff(text[:8192])
    except csv.Error:
        dialect = csv.excel

    rows = list(csv.reader(io.StringIO(text), dialect))
    if not rows:
        raise RuntimeError("CSV 文件无有效数据")

    header = [c.strip() for c in rows[0]]
    data_rows = []
    for row in rows[1:]:
        if all(c.strip() == "" for c in row):
            continue
        cells = [c.strip() for c in row] + [""] * (len(header) - len(row))
        data_rows.append(cells[:len(header)])

    return rows_to_markdown(header, data_rows)
