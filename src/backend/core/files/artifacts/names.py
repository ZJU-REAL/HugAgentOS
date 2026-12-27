"""Free names for new files, without asking the database about every candidate."""

from __future__ import annotations

from typing import Callable, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from core.db.artifact_scope import personal_artifact_predicates
from core.db.models import Artifact, UserFolder
from core.db.personal_file_names import check_name, conflict, numbered_names


def personal_names_like(db: Session, user_id: str, folder_id: Optional[str], filename: str) -> set[str]:
    """Names already used in a personal folder that start like ``filename``: every numbered copy."""
    stem = filename.rpartition(".")[0] or filename
    with db.no_autoflush:
        files = db.query(Artifact.filename).filter(
            Artifact.user_id == user_id, Artifact.user_folder_id == folder_id,
            Artifact.filename.startswith(stem, autoescape=True), Artifact.deleted_at.is_(None),
            *personal_artifact_predicates(Artifact),
        )
        folders = db.query(UserFolder.name).filter(
            UserFolder.user_id == user_id, UserFolder.parent_folder_id == folder_id,
            UserFolder.name.startswith(stem, autoescape=True), UserFolder.deleted_at.is_(None),
        )
        return {name for query in (files, folders) for (name,) in query}


def free_personal_name(
    db: Session, user_id: str, folder_id: Optional[str], filename: str, *,
    taken: Optional[Callable[[str], bool]] = None,
) -> str:
    """First free name in the folder: ``a.pdf``, then ``a (1).pdf``, ``a (2).pdf``…

    ``taken`` also rejects names used outside the artifact table (the space's directory).
    """
    used = personal_names_like(db, user_id, folder_id, filename)
    for candidate in numbered_names(filename):
        if candidate in used or (taken is not None and taken(candidate)):
            continue
        try:
            check_name(db, user_id, folder_id, candidate)
        except HTTPException as error:
            if error.status_code != 409:
                raise
            continue
        return candidate
    raise conflict()
