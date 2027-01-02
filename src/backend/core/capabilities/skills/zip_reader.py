"""Validate skill upload archives without marketplace persistence."""
from __future__ import annotations

import io
import zipfile
from typing import Any, Dict, List

from core.capabilities.constants import (
    JUNK_BASENAMES,
    SKILL_EXTRA_FILE_MAX_BYTES,
    SKILL_EXTRA_FILES_MAX_TOTAL_BYTES,
    SKILL_MD_NAME,
)
from core.capabilities.skills.binary_files import encode_upload, is_binary_value
from core.capabilities.skills.deps.detector import detect_dependencies
from core.capabilities.skills.skill_spec import (
    SkillSpecError,
    load_skill_metadata_from_str,
    split_frontmatter,
)
from core.capabilities.skills.store.files import normalize_file_path, safe_skill_id
from fastapi import HTTPException

# Matched against "/" + the entry path.
_JUNK_PATH_MARKERS = ("__MACOSX/", "/.git/", "/__pycache__/", "/.svn/", "/.hg/")


def _bad_request(detail: str) -> HTTPException:
    return HTTPException(status_code=400, detail=detail)


def _entries(zf: zipfile.ZipFile) -> Dict[str, zipfile.ZipInfo]:
    """The files by normalized path; ZipInfo is kept because that name may not exist in the archive."""
    entries: Dict[str, zipfile.ZipInfo] = {}
    for info in zf.infolist():
        raw_name = info.filename.replace("\\", "/")
        is_dir = raw_name.endswith("/")
        try:
            name = normalize_file_path(raw_name[:-1] if is_dir else raw_name)
        except ValueError as exc:
            raise _bad_request(str(exc)) from exc
        if is_dir:
            continue
        if name in entries:
            raise _bad_request(f"Duplicate skill file path: {name}")
        entries[name] = info
    # A file cannot also be a parent directory of another file.
    for name in entries:
        parts = name.split("/")
        if any("/".join(parts[:i]) in entries for i in range(1, len(parts))):
            raise _bad_request(f"Conflicting skill file path: {name}")
    return entries


def _read_skill_md(zf: zipfile.ZipFile, info: zipfile.ZipInfo, prefix: str):
    """``(skill id, SKILL.md, metadata)``; the folder names a skill whose frontmatter does not."""
    try:
        raw = zf.read(info).decode("utf-8")
        frontmatter, _ = split_frontmatter(raw)
    except SkillSpecError as exc:
        raise _bad_request(f"Invalid SKILL.md: {exc}")
    skill_id = frontmatter.get("name", "").strip() or prefix.rstrip("/").split("/")[-1]
    if not skill_id:
        raise _bad_request("SKILL.md missing 'name' in frontmatter")
    try:
        safe_skill_id(skill_id)
        return skill_id, raw, load_skill_metadata_from_str(raw, skill_id)
    except Exception as exc:  # noqa: BLE001
        raise _bad_request(f"Invalid skill: {exc}")


def _is_junk(path: str) -> bool:
    return path.rsplit("/", 1)[-1] in JUNK_BASENAMES or any(
        marker in f"/{path}" for marker in _JUNK_PATH_MARKERS
    )


def _pack_files(zf: zipfile.ZipFile, files: Dict[str, zipfile.ZipInfo]):
    """``(extra_files, skipped)``: what fits the storage policy, and why the rest was left out."""
    extra_files: Dict[str, str] = {}
    skipped: List[Dict[str, str]] = []
    total_size = 0
    for name, info in files.items():
        if info.file_size > SKILL_EXTRA_FILE_MAX_BYTES:
            limit = SKILL_EXTRA_FILE_MAX_BYTES // (1024 * 1024)
            skipped.append({"file": name, "reason": f"exceeds {limit}MB single-file ceiling"})
            continue
        try:
            stored = encode_upload(name, zf.read(info))
        except (KeyError, zipfile.BadZipFile):
            skipped.append({"file": name, "reason": "unreadable zip entry"})
            continue
        stored_size = len(stored.encode("utf-8"))
        if total_size + stored_size > SKILL_EXTRA_FILES_MAX_TOTAL_BYTES:
            limit = SKILL_EXTRA_FILES_MAX_TOTAL_BYTES // (1024 * 1024)
            skipped.append({"file": name, "reason": f"would exceed {limit}MB total ceiling"})
            continue
        total_size += stored_size
        extra_files[name] = stored
    return extra_files, skipped


def parse_skill_zip(data: bytes) -> Dict[str, Any]:
    """Parse and validate a skill zip; nothing is persisted."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise _bad_request("Invalid zip file")

    entries = _entries(zf)
    skill_md_path = next((n for n in entries if n.split("/")[-1] == SKILL_MD_NAME), None)
    if skill_md_path is None:
        raise _bad_request("No SKILL.md found in zip")
    prefix = skill_md_path[: -len(SKILL_MD_NAME)]
    skill_id, raw, meta = _read_skill_md(zf, entries[skill_md_path], prefix)
    extra_files, skipped = _pack_files(
        zf,
        {
            path[len(prefix) :]: info
            for path, info in entries.items()
            if path != skill_md_path and path.startswith(prefix) and not _is_junk(path)
        },
    )
    text_files = {name: text for name, text in extra_files.items() if not is_binary_value(text)}
    return {
        "skill_id": skill_id,
        "skill_content": raw,
        "meta": meta,
        "extra_files": extra_files,
        "dependencies": detect_dependencies(text_files),
        "skipped": skipped,
    }
