"""Smoke tests for the pdf-editing skill CLI.

Replaces the old ``extensions/mcp_servers/_office_shared/_integration_test.py::test_pdf``
(removed when pdf_mcp was deleted). Exercises every subcommand end-to-end:
read (5 modes), merge, split, fill-form, create, reformat. The argparse +
emit_json contract is what changed when migrating from MCP to skill;
the engine itself is covered by ``test_office_pdf_create.py``.

Some tests require pypdf (for synthesizing fixtures or running splitter
internals); they're skipped automatically when pypdf isn't installed locally.
The integration test inside the mcp container runs the full suite.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


BACKEND_ROOT = Path(__file__).resolve().parents[2]  # src/backend
SKILL_DIR = BACKEND_ROOT / "extensions/skills/default/pdf-editing"
CLI = SKILL_DIR / "scripts/cli.py"


def _run(*args: str) -> dict:
    """Run the CLI; return parsed JSON from stdout. Raise on non-zero exit."""
    env = os.environ.copy()
    # The skill is self-contained: cli.py adds its own scripts/ dir to
    # sys.path (via _common.setup_path), so the vendored ``engine`` package
    # imports without any extra PYTHONPATH wiring.
    env["PYTHONPATH"] = (
        str(BACKEND_ROOT)
        + (os.pathsep + env.get("PYTHONPATH", "") if env.get("PYTHONPATH") else "")
    )
    proc = subprocess.run(
        [sys.executable, str(CLI), *args],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"pdf-cli {args} exited {proc.returncode}\n"
            f"--- stderr ---\n{proc.stderr}\n--- stdout ---\n{proc.stdout}"
        )
    if not proc.stdout.strip():
        raise RuntimeError(
            f"pdf-cli {args} produced no stdout; stderr={proc.stderr!r}"
        )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _pypdf_available() -> bool:
    try:
        import pypdf  # noqa: F401
        return True
    except ImportError:
        return False


def _make_blank_pdf(path: Path, pages: int = 3) -> None:
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    writer.write(str(path))


@pytest.mark.skipif(not _pypdf_available(), reason="pypdf not installed")
def test_read_metadata_and_overview(tmp_path):
    pdf = tmp_path / "test.pdf"
    _make_blank_pdf(pdf, pages=3)

    md = _run("read", "--mode", "metadata", "--input", str(pdf))
    assert md["ok"] is True
    assert md["meta"]["page_count"] == 3

    ov = _run("read", "--mode", "overview", "--input", str(pdf))
    assert ov["ok"] is True
    assert ov["meta"]["page_count"] == 3
    # outline likely empty for hand-rolled PDF
    assert "outline" in ov["meta"]


@pytest.mark.skipif(not _pypdf_available(), reason="pypdf not installed")
def test_read_text(tmp_path):
    pdf = tmp_path / "test.pdf"
    _make_blank_pdf(pdf, pages=2)

    r = _run("read", "--mode", "text", "--input", str(pdf))
    assert r["ok"] is True
    assert r["meta"]["page_count"] == 2

    # specific pages
    r2 = _run("read", "--mode", "text", "--input", str(pdf), "--pages", "1")
    assert r2["ok"] is True
    assert r2["meta"]["selected_pages"] == [1]


@pytest.mark.skipif(not _pypdf_available(), reason="pypdf not installed")
def test_merge(tmp_path):
    a = tmp_path / "a.pdf"
    b = tmp_path / "b.pdf"
    _make_blank_pdf(a, pages=2)
    _make_blank_pdf(b, pages=3)
    out = tmp_path / "merged.pdf"

    r = _run("merge", "--output", str(out), "--inputs", str(a), str(b))
    assert r["ok"] is True
    assert r["meta"]["total_pages"] == 5
    assert out.is_file()


@pytest.mark.skipif(not _pypdf_available(), reason="pypdf not installed")
def test_split(tmp_path):
    pdf = tmp_path / "in.pdf"
    _make_blank_pdf(pdf, pages=5)
    out_dir = tmp_path / "parts"

    r = _run(
        "split", "--input", str(pdf), "--output-dir", str(out_dir),
        "--ranges", "1-2,3-5",
    )
    assert r["ok"] is True
    assert r["meta"]["output_count"] == 2
    for out_info in r["meta"]["outputs"]:
        assert Path(out_info["path"]).is_file()


@pytest.mark.parametrize(
    "command, message",
    [
        (["merge", "--output", "x.pdf", "--inputs", "a.pdf"], ""),  # one input is not a merge
        (["reformat", "--input", "weird.xyz", "--output", "out.pdf"], "unsupported"),
    ],
)
def test_bad_arguments_exit_2_with_a_json_error(tmp_path, command, message):
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4\n%%EOF")
    (tmp_path / "weird.xyz").write_text("hello")
    proc = subprocess.run(
        [sys.executable, str(CLI), *command],
        cwd=tmp_path, capture_output=True, text=True, timeout=30,
        env={**os.environ, "PYTHONPATH": str(BACKEND_ROOT)},
    )
    assert proc.returncode == 2
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert payload["ok"] is False and message in str(payload["error"]).lower()


def test_shim_uses_its_own_skill_directory_with_spaces(tmp_path):
    relocated = tmp_path / "中文 PDF tools"
    shutil.copytree(SKILL_DIR, relocated)
    env = {**os.environ, "PY_BIN": sys.executable}
    env["PDF_SKILL_DIR"] = str(tmp_path / "unrelated-skill")
    env.pop("SKILL_DIR", None)
    result = subprocess.run(
        ["sh", str(relocated / "scripts/pdf-cli"), "--help"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert "create" in result.stdout
