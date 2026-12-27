"""Store a user's upload: the chat's immutable snapshot, its row and the working copy in a space."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any, Dict, Optional
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.orm import Session

from core.db.models import Artifact, UserFolder, UserShadow
from core.db.personal_file_names import check_name
from core.db.repository.folder import lock_folder_owner
from core.files.artifacts.names import free_personal_name
from core.files.artifacts.service import artifact_upload_key, discard_object, new_upload_row
from core.files.spaces.leases import space_lock
from core.files.spaces.projects import folder_path
from core.files.spaces.quota import ensure_space_quota
from core.files.storage import get_storage
from core.files.upload_retry import prepare_upload

_NAME_ATTEMPTS = 5  # how often a name may be taken by another writer between the look and the lock


class _SentTwice(Exception):
    """The same upload arrived twice at once and the other request stored it."""


def _folder(db: Session, folder_id: str, user_id: str, *, lock: bool = False) -> UserFolder:
    query = db.query(UserFolder).filter(
        UserFolder.folder_id == folder_id, UserFolder.user_id == user_id, UserFolder.deleted_at.is_(None),
    ).populate_existing()
    folder = (query.with_for_update() if lock else query).first()
    if folder is None:
        raise HTTPException(status_code=400, detail="目标文件夹不存在")
    return folder


def store_upload(
    db: Session,
    *,
    user_id: str,
    content: bytes,
    filename: str,
    mime_type: Optional[str],
    chat_id: Optional[str],
    folder_id: Optional[str],
    upload_key: Optional[str],
    extra: Dict[str, Any],
    space: Any = None,
    grant: Any = None,
    directory: str = "",
) -> Artifact:
    """The stored upload; an earlier one when ``upload_key`` was already used for the same file.

    ``space`` (``SpaceFiles``) and ``grant`` say which space also gets the file; ``directory`` is
    where in a team's space. In the personal space the folder's own path decides.

    The bytes are stored first, under a key of their own. Only then is the account's space locked,
    to settle the quota, the name and the working copy, and the account's row, which settings and
    every new file also wait for, only while the row is written. Whatever fails, nothing stays.
    """
    target = grant.space_id if space is not None else "personal"

    def earlier_upload():
        return prepare_upload(
            db, key=upload_key, user_id=user_id, scope="personal", folder_id=folder_id,
            filename=filename, content=content, chat_id=chat_id, target=target,
        )

    def place() -> str:
        """The directory now: a rename may have finished since the request began."""
        if folder_id:
            _folder(db, folder_id, user_id)
        if target != "personal":
            return directory
        return folder_path(db, UserFolder, {"user_id": user_id}, folder_id)

    def path_in(base: str, name: str) -> str:
        return f"{base}/{name}" if base else name

    artifact_id, retry_meta, existing = earlier_upload()
    if existing is not None:
        name, key, size = existing.filename, existing.storage_key, existing.size_bytes
        base = place() if space is not None else ""
        db.commit()  # the row lock must not be held while waiting for the space's own lock
        if space is not None:
            space.copy_from(target, path_in(base, name), key, size, check_quota=False)
        return existing
    if folder_id:
        _folder(db, folder_id, user_id)
    db.commit()  # nothing is written yet; the transfer below must not hold the lock

    storage = space.storage if space is not None else get_storage()
    keyed = artifact_id is not None
    artifact_id = artifact_id or f"ua_{uuid4().hex[:16]}"
    # Two requests may carry one upload key: each stores its own object, and drops only that.
    key = artifact_upload_key(user_id, artifact_id, f"{uuid4().hex}/{filename}" if keyed else filename)
    storage_url = storage.upload_bytes(content, key)

    def record(name: str) -> Artifact:
        """Write the row, holding the account's row lock only from here to the commit."""
        if earlier_upload()[2] is not None:
            raise _SentTwice
        lock_folder_owner(db, UserShadow, "user_id", user_id)
        if folder_id:
            _folder(db, folder_id, user_id, lock=True)
        check_name(db, user_id, folder_id, name)
        meta = {**retry_meta, "upload_name": name} if retry_meta else {}
        artifact = new_upload_row(
            artifact_id=artifact_id, user_id=user_id, chat_id=chat_id, user_folder_id=folder_id,
            filename=name, size=len(content), mime_type=mime_type, storage_key=key,
            storage_url=storage_url, extra={**meta, **extra},
        )
        db.add(artifact)
        db.commit()
        db.refresh(artifact)
        return artifact

    def name_and_record() -> Artifact:
        db.expire_all()
        base = place()
        if space is not None:
            ensure_space_quota(db, storage, grant, len(content))
        for attempt in range(_NAME_ATTEMPTS):
            name = free_personal_name(
                db, user_id, folder_id, filename,
                taken=(lambda name: space.occupied(target, path_in(base, name))) if space is not None else None,
            )
            if space is not None:
                # Server-side copy: the snapshot stays as uploaded, this is the one users edit.
                space._copy_from(target, path_in(base, name), key, len(content), check_quota=False)
            try:
                return record(name)
            except BaseException as error:
                db.rollback()
                if space is not None:
                    discard_object(storage, grant.key(path_in(base, name)))
                if attempt == _NAME_ATTEMPTS - 1 or not _name_taken(db, error, user_id, folder_id, name):
                    raise
        raise AssertionError("unreachable")

    try:
        with space_lock(user_id, engine=db.get_bind()) if space is not None else nullcontext():
            return name_and_record()
    except BaseException as error:
        db.rollback()
        discard_object(storage, key)
        if isinstance(error, _SentTwice):
            return db.get(Artifact, artifact_id)
        raise


def _name_taken(db: Session, error: BaseException, user_id: str, folder_id: Optional[str], name: str) -> bool:
    """Another writer (a finished answer's files) took the name between the look and the lock."""
    if not isinstance(error, HTTPException) or error.status_code != 409:
        return False
    try:
        check_name(db, user_id, folder_id, name)
    except HTTPException:
        return True
    return False
