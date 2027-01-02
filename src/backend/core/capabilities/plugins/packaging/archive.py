"""Extract and locate plugin archives without accessing installed state."""

from __future__ import annotations

import io
import shutil
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Iterator

from core.capabilities.constants import (
    ARCHIVE_MAX_MEMBER_BYTES,
    ARCHIVE_MAX_MEMBERS,
    ARCHIVE_MAX_TOTAL_BYTES,
)
from core.capabilities.plugins.packaging.importer import find_manifest
from core.foundation.infra.exceptions import BadRequestError

MAX_ZIP_BYTES = 50 * 1024 * 1024  # pre-extraction cap for uploaded/imported plugin zips


def _locate_plugin_root(extract_dir: Path) -> Path:
    """Locate the plugin root in the extraction dir: prefer the directory containing a manifest; zips often wrap an extra directory level."""
    if find_manifest(extract_dir):
        return extract_dir
    subdirs = [c for c in extract_dir.iterdir() if c.is_dir()]
    if len(subdirs) == 1 and find_manifest(subdirs[0]):
        return subdirs[0]
    for d in sorted(extract_dir.rglob("*")):
        if d.is_dir() and find_manifest(d):
            return d
    raise BadRequestError(
        message="zip 内未找到插件清单（plugin.json / .claude-plugin / .codex-plugin）"
    )


def _check_expanded_size(members: list[zipfile.ZipInfo]) -> None:
    """Refuse an archive that would fill the disk; ``zipfile`` never writes past ``file_size``."""
    if len(members) > ARCHIVE_MAX_MEMBERS:
        raise BadRequestError(message=f"插件包文件过多（>{ARCHIVE_MAX_MEMBERS} 个）")
    if any(member.file_size > ARCHIVE_MAX_MEMBER_BYTES for member in members):
        raise BadRequestError(
            message=f"插件包内单个文件过大（>{ARCHIVE_MAX_MEMBER_BYTES // (1024 * 1024)}MB）"
        )
    if sum(member.file_size for member in members) > ARCHIVE_MAX_TOTAL_BYTES:
        raise BadRequestError(
            message=f"插件包解压后过大（>{ARCHIVE_MAX_TOTAL_BYTES // (1024 * 1024)}MB）"
        )


@contextmanager
def extract_plugin_zip(raw: bytes) -> Iterator[Path]:
    """Extract the plugin zip to a temp dir and locate the plugin root; yields that root dir and cleans up the temp dir on exit."""
    if len(raw) > MAX_ZIP_BYTES:
        raise BadRequestError(message=f"插件包过大（>{MAX_ZIP_BYTES // (1024 * 1024)}MB）")
    tmp_root = Path(tempfile.mkdtemp(prefix="plugin_import_"))
    try:
        extract_dir = tmp_root / "extracted"
        extract_dir.mkdir()
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                members = zf.infolist()
                _check_expanded_size(members)
                seen_targets: set[str] = set()
                for member in members:
                    # Some Windows ZIP writers store backslashes literally.
                    # Normalize them before both traversal checks and extraction
                    # so skills\foo\SKILL.md remains a portable skill directory.
                    normalized_name = member.filename.replace("\\", "/")
                    member_path = PurePosixPath(normalized_name)
                    parts = member_path.parts
                    if (
                        not parts
                        or member_path.is_absolute()
                        or ".." in parts
                        or parts[0].endswith(":")
                    ):
                        raise BadRequestError(message=f"非法压缩包条目：{member.filename}")
                    target_key = "/".join(parts)
                    if target_key in seen_targets:
                        raise BadRequestError(message=f"压缩包包含重复条目：{normalized_name}")
                    seen_targets.add(target_key)
                    target = extract_dir.joinpath(*parts)
                    if member.is_dir() or normalized_name.endswith("/"):
                        target.mkdir(parents=True, exist_ok=True)
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member) as source_file, target.open("wb") as target_file:
                        shutil.copyfileobj(source_file, target_file)
        except zipfile.BadZipFile:
            raise BadRequestError(message="不是有效的 zip 文件")
        yield _locate_plugin_root(extract_dir)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
