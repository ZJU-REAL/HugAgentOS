"""Artifact rows that hold the key of a file in a space.

The space's own file operations (``core.workspace.files.spaces.files``) keep these rows in step: a card
follows its file, and goes when the file goes. The callers commit, so their own rows change
together with these.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Optional

from core.foundation.config.environment import deployment_environment
from core.foundation.db.models import Artifact
from core.foundation.infra.time import utc_now
from sqlalchemy import update
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from core.workspace.files.spaces.access import SpaceGrant


def is_space_key(storage_key: Optional[str]) -> bool:
    return bool(storage_key) and str(storage_key).startswith(f"{deployment_environment()}/spaces/")


def in_a_space(storage_key: Any) -> Any:
    """:func:`is_space_key` as a condition on a column."""
    return storage_key.startswith(f"{deployment_environment()}/spaces/", autoescape=True)


def _rows_of(grant: SpaceGrant) -> Any:
    owner = Artifact.user_id if grant.kind == "personal" else getattr(Artifact, f"{grant.kind}_id")
    return owner == grant.owner_id


def follow_move(
    db: Session, grant: SpaceGrant, source: str, destination: str, *, directory: bool = False
) -> None:
    """Cards of a moved or renamed file go with it, now that the storage has it at ``destination``."""
    old, new = grant.key(source), grant.key(destination)
    if not directory:
        db.execute(
            update(Artifact)
            .where(_rows_of(grant), Artifact.storage_key == old)
            .values(storage_key=new)
        )
        return
    for row in db.query(Artifact).filter(
        _rows_of(grant), Artifact.storage_key.startswith(old + "/", autoescape=True)
    ):
        row.storage_key = new + row.storage_key[len(old) :]


def forget(db: Session, grant: SpaceGrant, path: str, *, directory: bool = False) -> None:
    """The file is gone, and so are the cards that open it."""
    key = grant.key(path)
    match = (
        Artifact.storage_key.startswith(key + "/", autoescape=True)
        if directory
        else Artifact.storage_key == key
    )
    db.execute(
        update(Artifact)
        .where(_rows_of(grant), match, Artifact.deleted_at.is_(None))
        .values(deleted_at=utc_now())
    )
