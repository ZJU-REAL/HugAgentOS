"""Provider-neutral object directory results."""
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

_UNSAFE = re.compile(r"[\\\x00-\x1f]")

@dataclass(frozen=True)
class StorageEntry:
    name: str
    key: str
    is_directory: bool = False
    size: int = 0
    modified_at: datetime | None = None
    etag: str | None = None
    version: str | None = None

@dataclass(frozen=True)
class DirectoryPage:
    entries: tuple[StorageEntry, ...]
    next_cursor: str | None = None

def validate_key(key: str, *, directory: bool = False) -> str:
    # Asked for every entry of every listing.
    if not isinstance(key, str) or _UNSAFE.search(key):
        raise ValueError("Invalid storage path")
    value = key.removesuffix("/") if directory else key
    if value and any(p in ("", ".", "..") for p in value.split("/")):
        raise ValueError("Storage paths must be canonical and relative")
    if not value and not directory:
        raise ValueError("An object path is required")
    return value + "/" if directory and value else value

def entries_below(prefix: str, objects: Iterable[StorageEntry], seen: set[str]) -> list[StorageEntry]:
    """``objects`` of a flat listing plus the directories they imply, each directory once.

    ``seen`` carries the directories already returned from one page to the next.
    """
    entries: list[StorageEntry] = []
    for item in objects:
        relative = item.key[len(prefix):]
        if not item.key.startswith(prefix) or "" in relative.removesuffix("/").split("/"):
            if item.key == prefix:
                continue  # the marker of the listed directory itself
            raise ValueError("Storage returned an invalid path")
        parts = relative.split("/")  # a directory marker ends in "/", so its last part is empty
        for depth in range(1, len(parts)):
            key = prefix + "/".join(parts[:depth]) + "/"
            if key not in seen:
                seen.add(key)
                entries.append(StorageEntry(parts[depth - 1], key, True))
        if parts[-1]:
            entries.append(item)
    return entries

def object_stamp(info: StorageEntry) -> str:
    """Changes whenever the object is written: its etag, or size and time on local disks."""
    return info.etag or f"{info.size}:{info.modified_at.isoformat() if info.modified_at else ''}"

def page_limit(limit: int) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ValueError("Directory page size must be between 1 and 1000")
    return limit


def require_empty(storage, prefix: str) -> None:
    """Raise OSError when the directory holds anything; a page may be empty and not the last."""
    cursor = None
    while True:
        page = storage.list_directory(prefix, cursor=cursor, limit=2)
        if page.entries:
            raise OSError("Directory is not empty")
        if not page.next_cursor:
            return
        cursor = page.next_cursor
