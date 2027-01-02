"""What a file id opens: the database row first, then the registry of generated files."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from core.foundation.db.models import Artifact
from core.workspace.files import storage as object_storage
from core.workspace.files.artifacts import store
from core.workspace.files.artifacts.local_reference import (
    is_registered_reference,
    resolve_reference,
)
from core.workspace.files.artifacts.space_rows import is_space_key
from core.workspace.files.edition import artifact_access_metadata


def get_artifact(file_id: str) -> Optional[dict[str, Any]]:
    """The registered file, or None when it is unknown or can no longer be opened.

    A reference to a file on the user's machine is authorized again on every call.
    """
    item = store.load_record(file_id)
    if item is None:
        return None
    if is_registered_reference(item):
        return resolve_reference(item)
    if local_path := item.get("path"):
        return item if Path(str(local_path)).is_file() else None
    return item if item.get("storage_key") else None


def stored_object(
    file_id: str, row_key: Optional[str], row_name: str = ""
) -> tuple[Optional[str], str]:
    """``(storage key, name)`` of a file whose database row holds ``row_key``.

    The row is authoritative: editing or moving a file gives it a new key and leaves the registry
    record of its creation behind. Only an empty key, or the placeholder ``artifacts/<file_id>`` of
    old rows, is looked up in the registry. What a failed registry read means is the caller's call.
    """
    if row_key and row_key != f"artifacts/{file_id}":
        return row_key, row_name
    item = get_artifact(file_id)
    if item and item.get("storage_key"):
        return item["storage_key"], item.get("name") or row_name
    return row_key, row_name


def find_artifact_item(file_id: str, db: Any) -> Optional[dict[str, Any]]:
    """The download record of a file; ``None`` when unknown.

    The database is authoritative because edition-specific moves can rewrite ``storage_key``.
    The registry only answers for tool-generated files that never got a row.
    """
    row = db.query(Artifact).filter(Artifact.artifact_id == file_id).first()
    if row is None:
        return get_artifact(file_id)
    name, size = row.filename or file_id, row.size_bytes or 0
    if is_space_key(row.storage_key):
        # The row points at the user's own file: its name and size are whatever they are now.
        # Once that file is gone, another one may take its place; this row must not open it.
        info = None if row.deleted_at else object_storage.get_storage().stat_object(row.storage_key)
        if info is None:
            return None
        name, size = row.storage_key.rpartition("/")[2], info.size
    return {
        "path": None,
        "name": name,
        "mime_type": row.mime_type or "application/octet-stream",
        "size": size,
        "storage_key": row.storage_key,
        "metadata": {
            "from_database": True,
            "deleted": row.deleted_at is not None,
            **artifact_access_metadata(row),
        },
    }
