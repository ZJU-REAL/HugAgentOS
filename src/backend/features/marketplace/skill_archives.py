"""Build skill zip archives from stored content or a skill directory."""
from __future__ import annotations
import io
import zipfile
from pathlib import Path
from typing import Dict
from core.capabilities.skills.binary_files import decode_binary, is_binary_value
from core.capabilities.constants import JUNK_BASENAMES, SKILL_MD_NAME, ZIP_SKIP_DIR_PARTS


def build_skill_zip(skill_id: str, skill_content: str, extra_files: Dict[str, str]) -> bytes:
    """Pack a DB skill as ``<skill_id>/...`` so it can be re-imported (inverse of ``parse_skill_zip``)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{skill_id}/{SKILL_MD_NAME}", skill_content or "")
        for rel, stored in (extra_files or {}).items():
            data = decode_binary(stored) if is_binary_value(stored) else str(stored).encode("utf-8")
            zf.writestr(f"{skill_id}/{rel}", data)
    return buf.getvalue()


def build_skill_zip_from_dir(skill_id: str, skill_dir: Path) -> bytes:
    """``build_skill_zip`` for an on-disk skill, without cache directories and junk files."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(skill_dir.rglob("*")):
            if not p.is_file() or p.name in JUNK_BASENAMES:
                continue
            rel = p.relative_to(skill_dir)
            if ZIP_SKIP_DIR_PARTS.intersection(rel.parts):
                continue
            zf.write(p, f"{skill_id}/{rel.as_posix()}")
    return buf.getvalue()
