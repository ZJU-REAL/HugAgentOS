"""Names in a user's own space: one live file or folder per directory and name.

Checked on every flush, so writers outside HTTP follow the rule too.
"""

from __future__ import annotations

from typing import Any

from core.foundation.db.edition import personal_artifact_scope_fields
from core.foundation.db.models.artifact import Artifact
from core.foundation.db.models.identity import UserFolder, UserShadow
from core.foundation.db.personal.file_indexes import conflict
from core.foundation.db.write_locks import lock_folder_owner
from fastapi import HTTPException
from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

_MAX_NAME_BYTES = 255


def personal_artifact_predicates(artifact_model: Any) -> list[Any]:
    """Conditions that leave an organization's files out, where the edition has them."""
    return [
        getattr(artifact_model, name).is_(value)
        for name, value in personal_artifact_scope_fields().items()
    ]


def is_personal_artifact(artifact: Any) -> bool:
    return all(
        getattr(artifact, name) == value for name, value in personal_artifact_scope_fields().items()
    )


def validate_filename(filename):
    if (
        not filename
        or filename in (".", "..")
        or any(c in filename for c in ("/", "\\", "\x00"))
        or len(filename.encode("utf-8")) > _MAX_NAME_BYTES
    ):
        raise HTTPException(400, "文件名必须是有效的单个路径名称，UTF-8 长度不能超过 255 字节")


def check_name(db, user_id, folder_id, filename, exclude_id=None, exclude_folder=None):
    validate_filename(filename)
    with db.no_autoflush:
        query = db.query(Artifact.artifact_id).filter(
            Artifact.user_id == user_id,
            Artifact.user_folder_id == folder_id,
            Artifact.filename == filename,
            Artifact.deleted_at.is_(None),
            *personal_artifact_predicates(Artifact),
        )
        if exclude_id:
            query = query.filter(Artifact.artifact_id != exclude_id)
        if query.first():
            raise conflict()
        folders = db.query(UserFolder.folder_id).filter(
            UserFolder.user_id == user_id,
            UserFolder.parent_folder_id == folder_id,
            UserFolder.name == filename,
            UserFolder.deleted_at.is_(None),
        )
        if exclude_folder:
            folders = folders.filter(UserFolder.folder_id != exclude_folder)
        if folders.first():
            raise conflict()


def numbered_names(filename, limit=1000):
    """``a.pdf``, then ``a (1).pdf``, ``a (2).pdf``… up to ``limit`` candidates."""
    stem, dot, ext = filename.rpartition(".")
    if not stem:  # no extension, or a dotfile such as ".env"
        stem, dot, ext = filename, "", ""
    for index in range(limit):
        yield filename if index == 0 else f"{stem} ({index}){dot}{ext}"


def _renamed_or_moved(db: Session, row: Any) -> bool:
    """Whether this flush gives a live personal file or folder a new place or name."""
    if isinstance(row, UserFolder):
        fields = ("user_id", "parent_folder_id", "name", "deleted_at")
    elif isinstance(row, Artifact) and is_personal_artifact(row):
        fields = ("user_id", "user_folder_id", "filename", "deleted_at")
        fields += tuple(
            name for name in personal_artifact_scope_fields() if name in inspect(row).attrs
        )
    else:
        return False
    return row.deleted_at is None and (
        row in db.new or any(inspect(row).attrs[key].history.has_changes() for key in fields)
    )


@event.listens_for(Session, "before_flush")
def validate_personal_filenames(db, flush_context, instances):
    candidates = [row for row in db.new.union(db.dirty) if _renamed_or_moved(db, row)]
    seen = set()
    with db.no_autoflush:
        # The same owner lock is used by folder creation, including batch uploads.
        for owner in sorted({row.user_id for row in candidates}):
            if db.query(UserShadow).filter(UserShadow.user_id == owner).first():
                lock_folder_owner(db, UserShadow, "user_id", owner)
        for row in candidates:
            if isinstance(row, UserFolder):
                key = (row.user_id, row.parent_folder_id, row.name)
                itself = {"exclude_folder": row.folder_id}
            else:
                key = (row.user_id, row.user_folder_id, row.filename)
                itself = {"exclude_id": row.artifact_id}
            if key in seen:
                raise conflict()
            seen.add(key)
            check_name(db, *key, **itself)
