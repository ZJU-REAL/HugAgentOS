"""How much a project's folder may hold."""

from __future__ import annotations

import os
from typing import Optional

from core.workspace.files import storage as object_storage
from core.workspace.files.spaces.projects import project_bytes

_DEFAULT_LIMIT_BYTES = 200 * 1024 * 1024


def capacity_limit() -> int:
    try:
        return max(1, int(os.getenv("PROJECT_FILE_CAPACITY_BYTES", str(_DEFAULT_LIMIT_BYTES))))
    except ValueError:
        return _DEFAULT_LIMIT_BYTES


def capacity_used(db, project, items: Optional[list[dict]] = None) -> int:
    """Bytes in the project's folder; ``items`` is its listing where the caller has one."""
    if project.kind == "local":
        return 0  # its files stay on the user's machine and use no cloud quota
    if items is None:
        return project_bytes(db, project, object_storage.get_storage())
    return sum(item["size_bytes"] for item in items)
