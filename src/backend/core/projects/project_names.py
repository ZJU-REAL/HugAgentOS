"""Project folder names and local workspace slugs."""
from __future__ import annotations
from typing import List, Tuple

def slugify(name: str) -> str:
    """Lowercase, ASCII-safe, hyphen-joined slug for the local sandbox mount name."""
    out = []
    for ch in (name or "").strip().lower():
        if ch.isalnum() and ord(ch) < 128:
            out.append(ch)
        elif ch in (" ", "-", "_", "."):
            out.append("-")
    slug = "".join(out).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug or "project"


def next_available_folder_name(base: str, existing: List) -> str:
    base = (base or "").strip() or "新项目"
    used = {row[0] for row in existing or []}
    if base not in used:
        return base
    index = 2
    while f"{base} ({index})" in used:
        index += 1
    return f"{base} ({index})"


def clean_folder_name(name: str) -> Tuple[bool, str]:
    """``(True, cleaned name)``, or ``(False, reason)``; personal and team folders share the rule."""
    cleaned = (name or "").strip()
    if not cleaned:
        return False, "文件夹名称不能为空"
    if len(cleaned) > 255:
        return False, "文件夹名称过长"
    if "/" in cleaned or "\\" in cleaned or any(ord(c) < 32 for c in cleaned) or cleaned in (".", ".."):
        return False, "文件夹名称非法（不能包含 / 或仅为 . / ..）"
    return True, cleaned
