"""Helpers for locating private desktop and system Office conversion tools."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

from core.foundation.infra.host_os.proc import no_window_kwargs


def _bundled_tool(name: str) -> Optional[str]:
    # Windows: runtime/python/python.exe; POSIX: runtime/python/bin/python3.11.
    executable = Path(sys.executable).resolve()
    for root in (executable.parent.parent, executable.parent.parent.parent):
        manifest = root / "native-tools.json"
        if not manifest.is_file():
            continue
        try:
            tools = json.loads(manifest.read_text(encoding="utf-8"))
            if not isinstance(tools, dict):
                continue
            entry = tools.get(name)
            if not isinstance(entry, dict):
                continue
            relative = Path(entry["path"])
            if relative.is_absolute() or ".." in relative.parts:
                continue
            binary = (root / relative).resolve()
            binary.relative_to(root)
            if binary.is_file() and (os.name == "nt" or os.access(binary, os.X_OK)):
                return str(binary)
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return None


def find_pandoc_binary() -> Optional[str]:
    return _bundled_tool("pandoc") or shutil.which("pandoc")


def find_libreoffice_binary() -> Optional[str]:
    bundled = _bundled_tool("libreoffice")
    if bundled:
        return bundled
    for command in ("libreoffice", "soffice"):
        resolved = shutil.which(command)
        if resolved:
            return resolved
    if os.name == "posix":
        binary = Path("/Applications/LibreOffice.app/Contents/MacOS/soffice")
        if binary.is_file() and os.access(binary, os.X_OK):
            return str(binary)
    return None


def convert_with_libreoffice(file_bytes: bytes, suffix: str, target_ext: str, *, label: str) -> bytes:
    """Convert ``file_bytes`` (a ``suffix`` file) to ``target_ext`` with headless LibreOffice.

    Each call gets its own user profile so concurrent conversions do not contend
    for one profile lock. ``label`` names the source format in error messages.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        input_path = os.path.join(tmpdir, f"input{suffix}")
        with open(input_path, "wb") as f:
            f.write(file_bytes)
        profile = Path(tmpdir, "lo-profile").resolve().as_uri()
        try:
            result = subprocess.run(
                [
                    find_libreoffice_binary() or "libreoffice",
                    f"-env:UserInstallation={profile}",
                    "--headless",
                    "--convert-to", target_ext,
                    "--outdir", tmpdir,
                    input_path,
                ],
                capture_output=True,
                text=True,
                timeout=120,
                **no_window_kwargs(),
            )
        except FileNotFoundError:
            raise RuntimeError(f"LibreOffice 未安装，无法解析 {label} 文件")
        except subprocess.TimeoutExpired:
            raise RuntimeError("LibreOffice 转换超时")

        output_path = os.path.join(tmpdir, f"input.{target_ext}")
        if not os.path.exists(output_path):
            raise RuntimeError(f"LibreOffice 转换 {label} 失败: {result.stderr[:300]}")
        with open(output_path, "rb") as f:
            return f.read()
