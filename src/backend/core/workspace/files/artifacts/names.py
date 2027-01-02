"""Free names for new files, without asking the database about every candidate."""

from __future__ import annotations

import logging
from typing import Callable, Optional

from core.foundation.db.models import Artifact, UserFolder
from core.foundation.db.personal.file_indexes import conflict
from core.foundation.db.personal.file_names import (
    check_name,
    numbered_names,
    personal_artifact_predicates,
)
from core.workspace.files.edition import artifact_name_target
from fastapi import HTTPException
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def _personal_names_like(
    db: Session, user_id: str, folder_id: Optional[str], filename: str
) -> set[str]:
    """Names already used in a personal folder that start like ``filename``: every numbered copy."""
    stem = filename.rpartition(".")[0] or filename
    with db.no_autoflush:
        files = db.query(Artifact.filename).filter(
            Artifact.user_id == user_id,
            Artifact.user_folder_id == folder_id,
            Artifact.filename.startswith(stem, autoescape=True),
            Artifact.deleted_at.is_(None),
            *personal_artifact_predicates(Artifact),
        )
        folders = db.query(UserFolder.name).filter(
            UserFolder.user_id == user_id,
            UserFolder.parent_folder_id == folder_id,
            UserFolder.name.startswith(stem, autoescape=True),
            UserFolder.deleted_at.is_(None),
        )
        return {name for query in (files, folders) for (name,) in query}


def _first_free(filename: str, taken: Callable[[str], bool], check: Callable[[str], None]) -> str:
    """First of ``a.pdf``, ``a (1).pdf``, ``a (2).pdf``… that is not ``taken`` and passes ``check``."""
    for candidate in numbered_names(filename):
        if taken(candidate):
            continue
        try:
            check(candidate)
        except HTTPException as error:
            if error.status_code != 409:
                raise
            continue
        return candidate
    raise conflict()


def free_personal_name(
    db: Session,
    user_id: str,
    folder_id: Optional[str],
    filename: str,
    *,
    taken: Optional[Callable[[str], bool]] = None,
) -> str:
    """First free name in a personal folder.

    ``taken`` also rejects names used outside the artifact table (the space's directory).
    """
    used = _personal_names_like(db, user_id, folder_id, filename)
    return _first_free(
        filename,
        lambda name: name in used or (taken is not None and taken(name)),
        lambda name: check_name(db, user_id, folder_id, name),
    )


def free_artifact_name(
    db: Session, user_id: str, fields: dict, filename: str, batch: set, *, strict: bool = False
) -> str:
    """First free name in the folder that ``fields`` (``artifact_scope_fields``) puts a file in.

    ``batch`` holds the names given out in one transaction, which the table does not show yet.
    """
    target = artifact_name_target(user_id, fields, strict)
    if target is None:
        return filename
    owner, folder_id, check = target
    # In a personal space one lookup finds the numbers in use.
    used = _personal_names_like(db, owner, folder_id, filename) if owner == user_id else set()
    name = _first_free(
        filename,
        lambda name: (check, owner, folder_id, name) in batch or name in used,
        lambda name: check(db, owner, folder_id, name),
    )
    batch.add((check, owner, folder_id, name))
    if name != filename:
        logger.info("artifact_name_renamed: %s -> %s", filename, name)
    return name
