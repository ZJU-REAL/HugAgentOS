"""Copy a skill or plugin package (directory, zip or tar) into a checked temporary directory."""

import io
import tarfile
import tempfile
import zipfile
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

from core.capabilities import archive
from core.capabilities.constants import (
    ARCHIVE_MAX_MEMBER_BYTES,
    ARCHIVE_MAX_MEMBERS,
    ARCHIVE_MAX_TOTAL_BYTES,
    SKILL_MD_NAME,
)
from core.capabilities.plugins.packaging.importer import find_manifest
from core.foundation.harness.capability_errors import IntegrityFailed
from core.foundation.harness.registry.host_runtime import local_publication
from core.foundation.infra.host_os.file_lock import locked


def _tar_files(data):
    files = {}
    total = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as package:
        for entry in package:
            name = entry.name
            while name.startswith("./"):
                name = name[2:]
            if entry.isdir():
                continue
            if not entry.isfile() or name in files:
                raise IntegrityFailed("links, special and duplicate entries are forbidden")
            total += entry.size
            if (
                len(files) >= ARCHIVE_MAX_MEMBERS
                or entry.size > ARCHIVE_MAX_MEMBER_BYTES
                or total > ARCHIVE_MAX_TOTAL_BYTES
            ):
                raise IntegrityFailed("package exceeds size limits")
            archive.normalize_member(name)
            with package.extractfile(entry) as stream:
                files[name] = stream.read(entry.size + 1)
            if len(files[name]) != entry.size:
                raise IntegrityFailed("invalid archive size")
    return files


@contextmanager
def snapshot(source_path):
    source = Path(source_path).expanduser()
    if not source.is_absolute():
        raise ValueError("source_path must be an absolute path")
    with tempfile.TemporaryDirectory(prefix="manager-package-") as temp:
        root = Path(temp) / "package"
        if source.is_dir():
            files, total = {}, 0
            for name, file, stat in archive.iter_file_stats(source):
                if stat.st_size > ARCHIVE_MAX_MEMBER_BYTES:
                    raise IntegrityFailed("package member too large")
                total += stat.st_size
                if total > ARCHIVE_MAX_TOTAL_BYTES or len(files) >= ARCHIVE_MAX_MEMBERS:
                    raise IntegrityFailed("package exceeds size limits")
                with file.open("rb") as stream:
                    raw = stream.read(min(stat.st_size + 1, ARCHIVE_MAX_MEMBER_BYTES + 1))
                if len(raw) != stat.st_size:
                    raise IntegrityFailed("source changed while reading")
                files[name] = raw
            archive.write_files(root, files)
        else:
            with source.open("rb") as stream:
                data = stream.read(ARCHIVE_MAX_TOTAL_BYTES + 1)
            if len(data) > ARCHIVE_MAX_TOTAL_BYTES:
                raise IntegrityFailed("archive too large")
            if zipfile.is_zipfile(io.BytesIO(data)):
                archive.extract_zip(data, root)
            else:
                archive.write_files(root, _tar_files(data))
        # Permit one conventional wrapper folder; never select the first of many roots.
        if not (root / SKILL_MD_NAME).is_file() and find_manifest(root) is None:
            children = list(root.iterdir())
            if len(children) == 1 and children[0].is_dir():
                root = children[0]
        yield root


def serialized(function):
    """Serialize device management mutations across processes, with a bounded wait."""

    @wraps(function)
    def run(*args, **kwargs):
        with locked(local_publication().management_lock_path(), timeout=35):
            return function(*args, **kwargs)

    return run
