"""Store a user's upload: the chat's immutable snapshot, its row and the working copy in a space."""

from __future__ import annotations

import hashlib
import json
from contextlib import nullcontext
from dataclasses import dataclass, replace
from typing import Any, Dict, Optional
from uuid import UUID, uuid4

from core.foundation.db.models import Artifact, UserFolder, UserShadow
from core.foundation.db.personal.file_names import check_name
from core.foundation.db.write_locks import lock_folder_owner
from core.workspace.files.artifacts.names import free_personal_name
from core.workspace.files.artifacts.service import (
    StoredObject,
    Upload,
    artifact_upload_key,
    discard_object,
    new_upload_id,
    new_upload_row,
)
from core.workspace.files.edition import upload_target_matches
from core.workspace.files.spaces.access import SpaceGrant
from core.workspace.files.spaces.files import SpaceFiles
from core.workspace.files.spaces.leases import space_lock
from core.workspace.files.spaces.projects import folder_path
from core.workspace.files.spaces.quota import ensure_space_quota
from core.workspace.files.storage import get_storage
from fastapi import HTTPException
from sqlalchemy.orm import Session

_NAME_ATTEMPTS = 5  # how often a name may be taken by another writer between the look and the lock
_PERSONAL = "personal"


@dataclass(frozen=True)
class SpaceCopy:
    """The space that also gets the file, as the copy users edit."""

    files: SpaceFiles
    grant: SpaceGrant
    directory: str = ""  # where in a team's space; in the personal one the folder's path decides


class _SentTwice(Exception):
    """The same upload arrived twice at once and the other request stored it."""


def store_upload(
    db: Session,
    upload: Upload,
    content: bytes,
    *,
    upload_key: Optional[str] = None,
    copy: Optional[SpaceCopy] = None,
) -> Artifact:
    """The stored upload; an earlier one when ``upload_key`` was already used for the same file.

    The bytes are stored first, under a key of their own. Only then is the account's space locked,
    to settle the quota, the name and the working copy, and the account's row, which settings and
    every new file also wait for, only while the row is written. Whatever fails, nothing stays.
    """
    return _UploadWriter(db, upload, content, upload_key, copy).store()


class _UploadWriter:
    def __init__(
        self,
        db: Session,
        upload: Upload,
        content: bytes,
        upload_key: Optional[str],
        copy: Optional[SpaceCopy],
    ):
        self.db, self.upload, self.content, self.copy = db, upload, content, copy
        self.target = copy.grant.space_id if copy is not None else _PERSONAL
        self.keyed = upload_key is not None
        self.artifact_id = (
            _retry_identity(upload.user_id, upload_key) if self.keyed else new_upload_id()
        )

    def store(self) -> Artifact:
        existing = self._earlier_upload()
        if existing is not None:
            return self._repeat(existing)
        if self.upload.folder_id:
            self._folder()
        self.db.commit()  # nothing is written yet; the transfer below must not hold the lock

        user_id, filename = self.upload.user_id, self.upload.filename
        storage = self.copy.files.storage if self.copy is not None else get_storage()
        # Two requests may carry one upload key: each stores its own object, and drops only that.
        filename = f"{uuid4().hex}/{filename}" if self.keyed else filename
        key = artifact_upload_key(user_id, self.artifact_id, filename)
        stored = StoredObject(key, storage.upload_bytes(self.content, key), len(self.content))
        try:
            with (
                space_lock(user_id, engine=self.db.get_bind())
                if self.copy is not None
                else nullcontext()
            ):
                return self._name_and_record(storage, stored)
        except BaseException as error:
            self.db.rollback()
            discard_object(storage, key)
            if isinstance(error, _SentTwice):
                return self.db.get(Artifact, self.artifact_id)
            raise

    def _fingerprint(self) -> str:
        """What the upload key was used for. The space enters only when it is not the personal one
        (a team project), so personal retries keep their identity."""
        upload = self.upload
        target = [_PERSONAL, upload.folder_id, upload.filename, upload.chat_id]
        if self.target != _PERSONAL:
            target.append(self.target)
        described = json.dumps(target, ensure_ascii=False).encode()
        return hashlib.sha256(described + b"\x00" + self.content).hexdigest()

    def _earlier_upload(self) -> Optional[Artifact]:
        """The upload this key already stored; 409 when it was another file or place."""
        if not self.keyed:
            return None
        # Serialize keyed writes for one user before taking any folder lock.
        lock_folder_owner(self.db, UserShadow, "user_id", self.upload.user_id)
        existing = self.db.query(Artifact).filter(Artifact.artifact_id == self.artifact_id).first()
        if existing is None:
            return None
        meta = existing.extra_data or {}
        if (
            not upload_target_matches(existing, _PERSONAL, self.upload.folder_id)
            # A renamed upload ("a (1).pdf") records its stored name; a later user rename still
            # counts as moved.
            or existing.filename != meta.get("upload_name", self.upload.filename)
            or existing.storage_key != meta.get("upload_storage_key")
            or existing.deleted_at is not None
            or meta.get("upload_fingerprint") != self._fingerprint()
        ):
            raise HTTPException(409, "上传内容或目标已改变，请创建新的上传任务")
        return existing

    def _repeat(self, existing: Artifact) -> Artifact:
        """Answer a retry with the stored upload, whose working copy may be missing."""
        name, key, size = existing.filename, existing.storage_key, existing.size_bytes
        path = self._path(name) if self.copy is not None else ""
        self.db.commit()  # the row lock must not be held while waiting for the space's own lock
        if self.copy is not None:
            self.copy.files.copy_from(self.target, path, key, size, check_quota=False)
        return existing

    def _folder(self, *, lock: bool = False) -> UserFolder:
        query = (
            self.db.query(UserFolder)
            .filter(
                UserFolder.folder_id == self.upload.folder_id,
                UserFolder.user_id == self.upload.user_id,
                UserFolder.deleted_at.is_(None),
            )
            .populate_existing()
        )
        folder = (query.with_for_update() if lock else query).first()
        if folder is None:
            raise HTTPException(status_code=400, detail="目标文件夹不存在")
        return folder

    def _directory(self) -> str:
        """The directory now: a rename may have finished since the request began."""
        if self.upload.folder_id:
            self._folder()
        if self.target != _PERSONAL:
            return self.copy.directory
        return folder_path(
            self.db, UserFolder, {"user_id": self.upload.user_id}, self.upload.folder_id
        )

    def _path(self, name: str, directory: Optional[str] = None) -> str:
        directory = self._directory() if directory is None else directory
        return f"{directory}/{name}" if directory else name

    def _name_and_record(self, storage: Any, stored: StoredObject) -> Artifact:
        db, copy, user_id = self.db, self.copy, self.upload.user_id
        db.expire_all()
        directory = self._directory()
        if copy is not None:
            ensure_space_quota(db, storage, copy.grant, stored.size)
        attempt = 0
        while True:
            name = free_personal_name(
                db,
                user_id,
                self.upload.folder_id,
                self.upload.filename,
                taken=(
                    (lambda name: copy.files.occupied(self.target, self._path(name, directory)))
                    if copy is not None
                    else None
                ),
            )
            path = self._path(name, directory)
            if copy is not None:
                # Server-side copy: the snapshot stays as uploaded, this is the one users edit.
                copy.files.copy_from_locked(
                    self.target, path, stored.key, stored.size, check_quota=False
                )
            try:
                return self._record(name, stored)
            except BaseException as error:
                db.rollback()
                if copy is not None:
                    discard_object(storage, copy.grant.key(path))
                attempt += 1
                if attempt == _NAME_ATTEMPTS or not self._name_taken(error, name):
                    raise

    def _record(self, name: str, stored: StoredObject) -> Artifact:
        """Write the row, holding the account's row lock only from here to the commit."""
        db, upload = self.db, self.upload
        if self._earlier_upload() is not None:
            raise _SentTwice
        lock_folder_owner(db, UserShadow, "user_id", upload.user_id)
        if upload.folder_id:
            self._folder(lock=True)
        check_name(db, upload.user_id, upload.folder_id, name)
        meta: Dict[str, Any] = {}
        if self.keyed:
            meta = {"upload_fingerprint": self._fingerprint(), "upload_name": name}
        named = replace(upload, filename=name, extra={**meta, **upload.extra})
        artifact = new_upload_row(self.artifact_id, named, stored)
        db.add(artifact)
        db.commit()
        db.refresh(artifact)
        return artifact

    def _name_taken(self, error: BaseException, name: str) -> bool:
        """Another writer (a finished answer's files) took the name between the look and the lock."""
        if not isinstance(error, HTTPException) or error.status_code != 409:
            return False
        try:
            check_name(self.db, self.upload.user_id, self.upload.folder_id, name)
        except HTTPException:
            return True
        return False


def _retry_identity(user_id: str, upload_key: str) -> str:
    """The stable id of an upload that may be sent again; authorization stays in the routes."""
    try:
        UUID(upload_key)
    except (ValueError, AttributeError):
        raise HTTPException(400, "上传重试标识非法")
    return "up_" + hashlib.sha256(json.dumps([user_id, upload_key]).encode()).hexdigest()[:48]
