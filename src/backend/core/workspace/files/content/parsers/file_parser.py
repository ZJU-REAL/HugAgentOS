"""Dispatch an uploaded file to the parser for its extension."""
from __future__ import annotations
import os
from typing import Optional
from core.workspace.files.content.parsers import pdf_parser
from core.workspace.files.content.parsers import presentation_parser
from core.workspace.files.content.parsers import spreadsheet_parser
from core.workspace.files.content.parsers import text_parser
from core.workspace.files.content.parsers import word_parser
from core.workspace.files.constants import PARSER_EXT_MAP, PARSER_RAW_TEXT_EXTS

def parse_file(file_bytes: bytes, filename: str) -> Optional[str]:
    """Extracted text/markdown by file extension, or None if the format is unsupported.

    Raises RuntimeError with a Chinese message on parse failure.
    """
    suffix = os.path.splitext(filename.lower())[1]
    kind = PARSER_EXT_MAP.get(suffix)

    if kind == "pdf":
        return pdf_parser.parse_pdf(file_bytes, filename)
    if kind == "docx":
        return word_parser.parse_docx(file_bytes)
    if kind == "doc_wps":
        return word_parser.parse_doc_wps(file_bytes, suffix)
    if kind == "txt":
        return text_parser.parse_txt(file_bytes)
    if kind == "xlsx":
        return spreadsheet_parser.parse_xlsx(file_bytes)
    if kind == "xls":
        return spreadsheet_parser.parse_xls(file_bytes, suffix)
    if kind == "csv":
        return spreadsheet_parser.parse_csv(file_bytes)
    if kind == "pptx":
        return presentation_parser.parse_pptx(file_bytes)
    if kind == "dps":
        return presentation_parser.parse_dps(file_bytes)
    if suffix in PARSER_RAW_TEXT_EXTS:
        return text_parser.parse_raw_text(file_bytes)
    return None
