"""The one conversion from a skill source to its files, and the path rules they obey."""
from __future__ import annotations

import hashlib
import shutil
from pathlib import Path, PurePosixPath
from core.capabilities.constants import SKILL_MD_NAME

_IGNORED_PARTS = {".git", "__pycache__", ".svn", ".hg"}


def safe_relative(name: str) -> str:
    path = PurePosixPath(name)
    if (
        not name
        or "\\" in name
        or "\x00" in name
        or path.is_absolute()
        or any(part in ("", ".", "..") for part in name.split("/"))
        or ":" in path.parts[0]
    ):
        raise ValueError(f"Invalid skill file path: {name!r}")
    return path.as_posix()


def normalize_file_path(name: str) -> str:
    """Accept legacy Windows separators, then apply the strict relative-path policy."""
    return safe_relative(name.replace("\\", "/"))


def safe_skill_id(skill_id: str) -> str:
    if "/" in safe_relative(skill_id) or skill_id.startswith("."):
        raise ValueError("Invalid skill id")
    return skill_id


def decode_files(content: str, extra: dict) -> dict[str, bytes]:
    """SKILL.md plus ``extra_files`` (text, or base64-flagged binary) as bytes."""
    from core.capabilities.skills.binary_files import decode_binary, is_binary_value

    files = {SKILL_MD_NAME: (content or "").encode("utf-8")}
    for name, value in (extra or {}).items():
        name = normalize_file_path(name)
        if name in files:
            raise ValueError(f"Duplicate skill file path: {name!r}")
        files[name] = decode_binary(value) if is_binary_value(value) else value.encode("utf-8")
    for name in files:
        if any(parent.as_posix() in files for parent in PurePosixPath(name).parents):
            raise ValueError(f"Conflicting skill file path: {name!r}")
    return files


def read_tree(root: Path) -> dict[str, bytes]:
    """Read a shipped skill folder, never following links outside it."""
    files = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if set(rel.parts) & _IGNORED_PARTS or path.suffix == ".pyc":
            continue
        if path.is_symlink():
            raise ValueError(f"Skill package contains a symlink: {rel}")
        if path.is_file():
            files[safe_relative(rel.as_posix())] = path.read_bytes()
    return files


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def tree_digest(files: dict[str, bytes]) -> str:
    h = hashlib.sha256()
    for name in sorted(files):
        h.update(name.encode("utf-8") + b"\0" + digest(files[name]).encode("ascii") + b"\0")
    return h.hexdigest()


def directories(names) -> list[str]:
    """Every parent directory of ``names``, shallow first."""
    found = {
        parent.as_posix()
        for name in names
        for parent in PurePosixPath(name).parents
        if parent != PurePosixPath(".")
    }
    return sorted(found, key=lambda d: (d.count("/"), d))


def remove_entry(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)
