"""Detect runtime dependencies (pip / npm / apt) from a skill's bundled files."""

from __future__ import annotations

import ast
import json
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore

__all__ = ["detect_dependencies", "IMPORT_TO_PYPI"]

IMPORT_TO_PYPI: Dict[str, str] = {
    "cv2": "opencv-python", "PIL": "Pillow", "yaml": "PyYAML", "bs4": "beautifulsoup4",
    "sklearn": "scikit-learn", "skimage": "scikit-image", "docx": "python-docx",
    "pptx": "python-pptx", "fitz": "PyMuPDF", "dotenv": "python-dotenv",
    "magic": "python-magic", "Crypto": "pycryptodome", "OpenSSL": "pyOpenSSL",
    "serial": "pyserial", "MySQLdb": "mysqlclient", "pymysql": "PyMySQL",
    "psycopg2": "psycopg2-binary", "google.cloud": "google-cloud",
    "googleapiclient": "google-api-python-client", "win32com": "pywin32",
    "pythoncom": "pywin32", "jwt": "PyJWT", "attr": "attrs",
    "dateutil": "python-dateutil", "OpenGL": "PyOpenGL", "tlz": "toolz",
    "lxml": "lxml", "PySide2": "PySide2", "PyQt5": "PyQt5", "PyQt6": "PyQt6",
    "tomli": "tomli", "ruamel": "ruamel.yaml", "tensorflow_hub": "tensorflow-hub",
    "tensorflow_datasets": "tensorflow-datasets", "tensorflow_addons": "tensorflow-addons",
    "ujson": "ujson", "msgpack": "msgpack",
}

_REQUIREMENTS_LINE_RE = re.compile(r"^\s*(?P<name>[A-Za-z0-9._-]+)\s*(?P<spec>(?:[<>=!~]=?|==).+)?\s*(?:#.*)?$")
_STDLIB = frozenset(sys.stdlib_module_names) | {"__future__", "typing_extensions"}
_DYNAMIC_IMPORT_RE = re.compile(r"\bimportlib\.import_module\b")
_SOURCE_PRIORITY = {
    "manual": 0, "requirements.txt": 1, "pyproject.toml": 2,
    "package.json": 2, "apt-requirements.txt": 2, "static_scan": 3,
}


def _parse_requirements_txt(text: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "-")):
            continue
        clean = re.sub(r"\[.*?\]", "", line.split(";", 1)[0].strip())
        if (m := _REQUIREMENTS_LINE_RE.match(clean)) and (name := m.group("name").strip()):
            out.append({"name": name, "version": (m.group("spec") or "").strip() or None})
    return out


def _parse_pyproject_toml(text: str) -> List[Dict[str, Any]]:
    if tomllib is None:
        return []
    try:
        data = tomllib.loads(text)
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    proj_deps = (data.get("project") or {}).get("dependencies") or []
    if isinstance(proj_deps, list):
        for entry in proj_deps:
            if isinstance(entry, str):
                out.extend(_parse_requirements_txt(entry))
    poetry_deps = ((data.get("tool") or {}).get("poetry") or {}).get("dependencies") or {}
    if isinstance(poetry_deps, dict):
        for name, value in poetry_deps.items():
            if name.lower() == "python":
                continue
            if isinstance(value, str):
                out.append({"name": name, "version": value if value.strip() != "*" else None})
            elif isinstance(value, dict):
                ver = value.get("version")
                out.append({"name": name, "version": ver if ver and ver != "*" else None})
    return out


def _parse_package_json(text: str) -> List[Dict[str, Any]]:
    try:
        deps = (json.loads(text).get("dependencies") or {})
    except json.JSONDecodeError:
        return []
    if not isinstance(deps, dict):
        return []
    return [{"name": name, "version": str(ver) if ver and str(ver) != "*" else None} for name, ver in deps.items()]


def _parse_apt_lines(text: str) -> List[Dict[str, Any]]:
    return [{"name": line, "version": None} for raw in text.splitlines() if (line := raw.split("#", 1)[0].strip())]


def _intra_skill_modules(extra_files: Dict[str, str]) -> set[str]:
    mods: set[str] = set()
    for path in extra_files:
        if not path.endswith(".py"):
            continue
        parts = path.split("/")
        mods.update(seg for seg in parts[:-1] if seg)
        mods.add(parts[-1][:-3])
    return mods


def _is_test_file(path: str) -> bool:
    segs = path.lower().split("/")
    base = segs[-1]
    return base == "conftest.py" or base.startswith("test_") or base.endswith("_test.py") or any(s in ("test", "tests") for s in segs[:-1])


def _register(top: str, seen: Dict[str, Dict[str, Any]], intra: set[str]) -> None:
    if top and top not in _STDLIB and top not in intra:
        pypi = IMPORT_TO_PYPI.get(top, top)
        seen.setdefault(pypi, {"name": pypi, "version": None, "source": "static_scan"})


def _scan_py_imports(extra_files: Dict[str, str]) -> Tuple[List[Dict[str, Any]], List[str]]:
    seen: Dict[str, Dict[str, Any]] = {}
    warnings: List[str] = []
    intra = _intra_skill_modules(extra_files)
    for path, content in extra_files.items():
        if not path.endswith(".py") or _is_test_file(path):
            continue
        try:
            tree = ast.parse(content)
        except SyntaxError as exc:
            warnings.append(f"{path}: 解析失败 ({exc.msg})")
            continue
        if _DYNAMIC_IMPORT_RE.search(content):
            warnings.append(f"{path}: 使用了 importlib.import_module，可能漏扫动态依赖")
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    _register(alias.name.split(".", 1)[0], seen, intra)
            elif isinstance(node, ast.ImportFrom) and not (node.level and node.level > 0) and node.module:
                _register(node.module.split(".", 1)[0], seen, intra)
    return list(seen.values()), warnings


def _merge(out: Dict[str, Dict[str, Any]], entry: Dict[str, Any], source: str) -> None:
    name = entry["name"]
    existing = out.get(name)
    cand = {"name": name, "version": entry.get("version"), "source": source}
    if existing is None:
        out[name] = cand
        return
    if _SOURCE_PRIORITY.get(source, 99) < _SOURCE_PRIORITY.get(existing["source"], 99):
        if not cand["version"] and existing.get("version"):
            cand["version"] = existing["version"]
        out[name] = cand
    elif not existing.get("version") and cand.get("version"):
        existing["version"] = cand["version"]


def detect_dependencies(extra_files: Optional[Dict[str, str]]) -> Dict[str, Any]:
    if not extra_files:
        return {"pip": [], "npm": [], "apt": [], "warnings": []}
    pip: Dict[str, Dict[str, Any]] = {}
    npm: Dict[str, Dict[str, Any]] = {}
    apt: Dict[str, Dict[str, Any]] = {}
    warnings: List[str] = []
    for path, content in extra_files.items():
        base = path.rsplit("/", 1)[-1].lower()
        try:
            if base.startswith("requirements") and base.endswith(".txt"):
                for entry in _parse_requirements_txt(content):
                    _merge(pip, entry, "requirements.txt")
            elif base == "pyproject.toml":
                for entry in _parse_pyproject_toml(content):
                    _merge(pip, entry, "pyproject.toml")
            elif base == "package.json":
                for entry in _parse_package_json(content):
                    _merge(npm, entry, "package.json")
            elif base in ("apt-requirements.txt", "aptfile", "apt.txt"):
                for entry in _parse_apt_lines(content):
                    _merge(apt, entry, "apt-requirements.txt")
        except Exception as exc:
            warnings.append(f"{path}: 解析失败 ({exc})")

    static_deps, static_warnings = _scan_py_imports(extra_files)
    for entry in static_deps:
        _merge(pip, entry, "static_scan")
    warnings.extend(static_warnings)
    return {
        "pip": sorted(pip.values(), key=lambda d: d["name"].lower()),
        "npm": sorted(npm.values(), key=lambda d: d["name"].lower()),
        "apt": sorted(apt.values(), key=lambda d: d["name"].lower()),
        "warnings": warnings,
    }
