"""Round-trip tests for skill zip export (build_skill_zip / build_skill_zip_from_dir) and import."""

from __future__ import annotations

import io
import zipfile

import pytest
from core.capabilities.skills.binary_files import decode_binary, encode_binary, is_binary_value
from features.marketplace.skill_archives import build_skill_zip, build_skill_zip_from_dir
from core.capabilities.skills.zip_reader import parse_skill_zip
from fastapi import HTTPException

SKILL_MD = """---
name: demo-skill
display_name: 演示技能
description: 用于测试导出的演示技能
version: 1.2.0
---

## 步骤

1. 做点什么
"""

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def test_build_skill_zip_roundtrip():
    extra = {
        "scripts/run.py": "print('hi')\n",
        "assets/logo.png": encode_binary(PNG_BYTES),
    }
    data = build_skill_zip("demo-skill", SKILL_MD, extra)

    zf = zipfile.ZipFile(io.BytesIO(data))
    names = set(zf.namelist())
    assert names == {
        "demo-skill/SKILL.md",
        "demo-skill/scripts/run.py",
        "demo-skill/assets/logo.png",
    }
    # binary-marked value is restored to the original bytes (not base64 text)
    assert zf.read("demo-skill/assets/logo.png") == PNG_BYTES

    # the exported package can be parsed back as-is by parse_skill_zip
    parsed = parse_skill_zip(data)
    assert parsed["skill_id"] == "demo-skill"
    assert parsed["skill_content"] == SKILL_MD
    assert parsed["extra_files"]["scripts/run.py"] == "print('hi')\n"
    stored_png = parsed["extra_files"]["assets/logo.png"]
    assert is_binary_value(stored_png)
    assert decode_binary(stored_png) == PNG_BYTES


def test_build_skill_zip_from_dir(tmp_path):
    root = tmp_path / "demo-skill"
    (root / "scripts").mkdir(parents=True)
    (root / "__pycache__").mkdir()
    (root / "SKILL.md").write_text(SKILL_MD, encoding="utf-8")
    (root / "scripts" / "run.py").write_text("print('hi')\n", encoding="utf-8")
    (root / "assets").mkdir()
    (root / "assets" / "logo.png").write_bytes(PNG_BYTES)
    (root / "__pycache__" / "run.cpython-311.pyc").write_bytes(b"\x00")
    (root / ".DS_Store").write_bytes(b"\x00")

    data = build_skill_zip_from_dir("demo-skill", root)
    zf = zipfile.ZipFile(io.BytesIO(data))
    names = set(zf.namelist())
    assert names == {
        "demo-skill/SKILL.md",
        "demo-skill/scripts/run.py",
        "demo-skill/assets/logo.png",
    }
    assert zf.read("demo-skill/assets/logo.png") == PNG_BYTES
    assert parse_skill_zip(data)["skill_id"] == "demo-skill"


def test_validate_skill_file_path():
    from core.capabilities.skills.management import validate_skill_file_path

    assert validate_skill_file_path("scripts/run.py") == "scripts/run.py"
    assert validate_skill_file_path("/config.json") == "config.json"
    assert validate_skill_file_path("a\\b") == "a/b"
    for bad in ("../evil.py", "a/../../b", "", "a//b", ".", "C:\\file"):
        with pytest.raises(HTTPException):
            validate_skill_file_path(bad)


def _zip(*entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return buf.getvalue()


@pytest.mark.parametrize("prefix", ["", "demo/", "demo\\"])
def test_windows_zip_paths_are_normalized(prefix):
    data = _zip((prefix + "SKILL.md", SKILL_MD), (prefix + "scripts\\rank_objects.py", "print(1)"))
    assert parse_skill_zip(data)["extra_files"] == {"scripts/rank_objects.py": "print(1)"}


@pytest.mark.parametrize(
    "names",
    [
        ["../escape"], ["..\\escape"], ["/absolute"], ["\\absolute"], ["C:\\file"], ["a//b"], ["a/./b"],
        ["a\\..\\b"],
        ["scripts/run.py", "scripts\\run.py"],  # collide once normalized
        ["scripts", "scripts/run.py"],  # a file and a directory of one name
    ],
)
def test_zip_rejects_unsafe_or_conflicting_paths(names):
    with pytest.raises(HTTPException) as exc:
        parse_skill_zip(_zip(("SKILL.md", SKILL_MD), *((name, "x") for name in names)))
    assert exc.value.status_code == 400


def test_stored_paths_normalize_without_silent_overwrite():
    from core.capabilities.skills.store.files import decode_files

    assert decode_files("body", {"scripts\\run.py": "code"})["scripts/run.py"] == b"code"
    for files in (
        {"scripts/run.py": "one", "scripts\\run.py": "two"},
        {"..\\escape": "bad"},
        {"scripts": "file", "scripts/run.py": "code"},
    ):
        with pytest.raises(ValueError):
            decode_files("body", files)
