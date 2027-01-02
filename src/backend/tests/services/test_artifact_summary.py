"""Artifact summaries by file type."""

import io

import pytest

from core.workspace.files.artifacts.summary import build_summary


# ── Plain text & markdown ─────────────────────────────────────────────────────


# ── Code ──────────────────────────────────────────────────────────────────────


# ── XLSX ──────────────────────────────────────────────────────────────────────

def test_xlsx_shows_sheets_headers_rows():
    pytest.importorskip("openpyxl")
    from openpyxl import Workbook

    wb = Workbook()
    ws1 = wb.active
    ws1.title = "员工信息"
    ws1.append(["姓名", "部门", "岗位"])
    ws1.append(["张三", "工程部", "工程师"])
    ws1.append(["李四", "市场部", "经理"])

    ws2 = wb.create_sheet("薪酬数据")
    ws2.append(["工号", "基本薪资", "奖金"])
    ws2.append(["E001", 10000, 5000])

    buf = io.BytesIO()
    wb.save(buf)

    summary = build_summary(buf.getvalue(), "hr.xlsx",
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    assert "共 2 个 sheet" in summary
    assert "员工信息" in summary
    assert "薪酬数据" in summary
    assert "姓名" in summary
    assert "张三" in summary


# ── CSV ───────────────────────────────────────────────────────────────────────


# ── Image ─────────────────────────────────────────────────────────────────────

def test_image_shows_mime_and_size():
    # Fake image bytes — PIL will fail, we should still get a basic summary
    body = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
    summary = build_summary(body, "logo.png", "image/png")
    assert "[图片]" in summary
    assert "logo.png" in summary
    assert "image/png" in summary


# ── Generic fallback ──────────────────────────────────────────────────────────


# ── Error resilience ─────────────────────────────────────────────────────────


def test_build_summary_never_raises():
    # Garbage bytes across all extension paths
    for filename in ["bad.pdf", "bad.docx", "bad.xlsx", "bad.csv",
                     "bad.pptx", "bad.md", "bad.py", "unknown.xyz"]:
        summary = build_summary(b"\x00\x01\x02", filename, "")
        assert isinstance(summary, str)


# ── Summary hard cap ─────────────────────────────────────────────────────────

# ── build_summary_from_text (the parsed-text cache path) ──────────────────


def test_from_text_markdown_uses_line_truncation():
    from core.workspace.files.artifacts.summary import build_summary_from_text
    text = "\n".join(f"# H{i}" for i in range(50))
    out = build_summary_from_text(text, "notes.md", "text/markdown")
    assert "# H0" in out
    assert "# H29" in out
    assert "# H30" not in out
    assert "共 50 行" in out


def test_summary_respects_hard_cap():
    pytest.importorskip("openpyxl")
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Huge"
    # Generate many rows with long cell values
    for i in range(100):
        ws.append([f"col{j}_value_is_long_enough_{i}" for j in range(20)])
    buf = io.BytesIO()
    wb.save(buf)

    summary = build_summary(buf.getvalue(), "huge.xlsx", "")
    assert len(summary) <= 1001  # _MAX_SUMMARY_CHARS + "…"
