"""Validate skill upload archives without marketplace persistence."""
from __future__ import annotations
import io
import zipfile
from typing import Any, Dict, List
from core.capabilities.skills.binary_files import encode_upload, is_binary_value
from core.capabilities.constants import (
    JUNK_BASENAMES,
    SKILL_EXTRA_FILES_MAX_TOTAL_BYTES,
    SKILL_EXTRA_FILE_MAX_BYTES,
    SKILL_MD_NAME,
)
from core.capabilities.skills.deps.detector import detect_dependencies
from core.capabilities.skills.registry import SkillSpecError, load_skill_metadata_from_str, split_frontmatter
from fastapi import HTTPException

def parse_skill_zip(data: bytes) -> Dict[str, Any]:
    """Parse and validate a skill zip; nothing is persisted."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise HTTPException(status_code=400, detail="Invalid zip file")

    from core.capabilities.skills.store.files import normalize_file_path, safe_skill_id

    # Preserve ZipInfo for reads: normalized names may not exist in the archive.
    entries = {}
    for info in zf.infolist():
        raw_name = info.filename.replace("\\", "/")
        is_dir = raw_name.endswith("/")
        try:
            name = normalize_file_path(raw_name[:-1] if is_dir else raw_name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if is_dir:
            continue
        if name in entries:
            raise HTTPException(status_code=400, detail=f"Duplicate skill file path: {name}")
        entries[name] = info
    # A file cannot also be a parent directory of another file.
    for name in entries:
        parts = name.split("/")
        if any("/".join(parts[:i]) in entries for i in range(1, len(parts))):
            raise HTTPException(status_code=400, detail=f"Conflicting skill file path: {name}")

    skill_md_paths = [n for n in entries if n.split("/")[-1] == SKILL_MD_NAME]
    if not skill_md_paths:
        raise HTTPException(status_code=400, detail="No SKILL.md found in zip")

    skill_md_path = skill_md_paths[0]
    prefix = skill_md_path[: -len(SKILL_MD_NAME)]

    try:
        raw = zf.read(entries[skill_md_path]).decode("utf-8")
        fm, _ = split_frontmatter(raw)
        skill_id = fm.get("name", "").strip()
        if not skill_id:
            if prefix:
                skill_id = prefix.rstrip("/").split("/")[-1]
            else:
                raise HTTPException(status_code=400, detail="SKILL.md missing 'name' in frontmatter")
    except SkillSpecError as e:
        raise HTTPException(status_code=400, detail=f"Invalid SKILL.md: {e}")

    try:
        safe_skill_id(skill_id)
        meta = load_skill_metadata_from_str(raw, skill_id)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Invalid skill: {e}")

    JUNK_PATH_MARKERS = ("__MACOSX/", "/.git/", "/__pycache__/", "/.svn/", "/.hg/")
    extra_files: Dict[str, str] = {}
    skipped: List[Dict[str, str]] = []
    total_size = 0
    for entry, info in entries.items():
        if entry == skill_md_path or not entry.startswith(prefix):
            continue
        rel_name = entry[len(prefix):]
        base = rel_name.rsplit("/", 1)[-1]
        if base in JUNK_BASENAMES or any(m in f"/{entry}" for m in JUNK_PATH_MARKERS):
            continue
        if info.file_size > SKILL_EXTRA_FILE_MAX_BYTES:
            skipped.append({"file": rel_name, "reason": f"exceeds {SKILL_EXTRA_FILE_MAX_BYTES // (1024 * 1024)}MB single-file ceiling"})
            continue
        try:
            file_bytes = zf.read(info)
        except (KeyError, zipfile.BadZipFile):
            skipped.append({"file": rel_name, "reason": "unreadable zip entry"})
            continue
        stored = encode_upload(rel_name, file_bytes)
        stored_size = len(stored.encode("utf-8"))
        if total_size + stored_size > SKILL_EXTRA_FILES_MAX_TOTAL_BYTES:
            skipped.append({"file": rel_name, "reason": f"would exceed {SKILL_EXTRA_FILES_MAX_TOTAL_BYTES // (1024 * 1024)}MB total ceiling"})
            continue
        total_size += stored_size
        extra_files[rel_name] = stored

    dependencies = detect_dependencies(
        {fn: c for fn, c in extra_files.items() if not is_binary_value(c)}
    )
    return {
        "skill_id": skill_id,
        "skill_content": raw,
        "meta": meta,
        "extra_files": extra_files,
        "dependencies": dependencies,
        "skipped": skipped,
    }
