"""Bounded UTF-8 artifact editing with permission checks and versioned saves."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import PurePosixPath

from fastapi import HTTPException
from sqlalchemy import update

from core.foundation.auth.edition import resolve_artifact_access
from core.foundation.db.models import Artifact
from core.workspace.files import storage as object_storage
from core.workspace.files.artifacts.service import discard_replaced
from core.workspace.files.artifacts.space_files import locate
from core.workspace.files.artifacts.space_rows import is_space_key
from core.workspace.files.edition import artifact_access_metadata
from core.workspace.files.spaces.files import SpaceFiles
from core.workspace.files.spaces.text import SpaceText, decode_text, encode_text
from core.foundation.infra.failures import record_best_effort_failure
from core.foundation.infra.time import utc_now
from core.workspace.files.constants import EDITABLE_TEXT_EXTENSIONS, EDITABLE_TEXT_MAX_BYTES


class ArtifactTextService:
    def __init__(self, db):
        self.db = db

    def _authorized(self, file_id, actor, *, write=False):
        artifact = (
            self.db.query(Artifact)
            .filter(Artifact.artifact_id == file_id, Artifact.deleted_at.is_(None))
            .populate_existing()
            .first()
        )
        metadata = artifact_access_metadata(artifact) if artifact else {}
        level = (
            resolve_artifact_access(
                self.db, actor, metadata.get("owner_id"), metadata.get("scope_id")
            )
            if artifact
            else "none"
        )
        if level == "none":
            raise HTTPException(404, "文件不存在或无权访问")
        if write and level not in ("edit", "admin"):
            raise HTTPException(403, "当前文件只读")
        name = PurePosixPath(artifact.filename).name
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        mime = (artifact.mime_type or "").lower()
        if mime.startswith(("image/", "audio/", "video/")) or (
            ext not in EDITABLE_TEXT_EXTENSIONS and not mime.startswith("text/")
        ):
            raise HTTPException(415, "此格式不支持在线编辑")
        if artifact.size_bytes > EDITABLE_TEXT_MAX_BYTES:
            raise HTTPException(413, "在线编辑最多支持 2 MiB 文本")
        return artifact, level

    @staticmethod
    def _stamped(storage_key, changed_at, data):
        # Include storage generation to reject changes even when bytes match again.
        return hashlib.sha256(
            storage_key.encode() + b"\0" + str(changed_at).encode() + b"\0" + data
        ).hexdigest()

    def _document(self, artifact, level, data):
        return {
            "file_id": artifact.artifact_id,
            "name": artifact.filename,
            "content": decode_text(data),
            "revision": self._stamped(
                artifact.storage_key, artifact.updated_at or artifact.created_at, data
            ),
            "size": len(data),
            "can_edit": level in ("edit", "admin"),
        }

    def _in_space(self, artifact, actor, operation):
        """The row is a file of a space: edit that file, with the space's own checks."""
        file_id = artifact.artifact_id
        self.db.commit()  # no transaction may stay open while waiting for the space's own lock
        grant, path = locate(self.db, actor, artifact.storage_key)
        document = operation(SpaceText(SpaceFiles(self.db, actor, object_storage.get_storage())), grant.space_id, path)
        return {"file_id": file_id, **document}

    def read(self, file_id, actor):
        artifact, level = self._authorized(file_id, actor)
        if is_space_key(artifact.storage_key):
            return self._in_space(artifact, actor, lambda text, space, path: text.read(space, path))
        try:
            data = object_storage.get_storage().download_bytes(artifact.storage_key)
        except Exception as exc:
            raise HTTPException(503, "文件读取失败，请重试") from exc
        return self._document(artifact, level, data)

    def save(self, file_id, actor, content, revision):
        data = encode_text(content)
        artifact, level = self._authorized(file_id, actor, write=True)
        if is_space_key(artifact.storage_key):
            return self._in_space(artifact, actor, lambda text, space, path: text.save(space, path, content, revision))
        storage = object_storage.get_storage()
        old_key, old_time, created = artifact.storage_key, artifact.updated_at, artifact.created_at
        # The transfers hold neither a transaction nor a row lock: the UPDATE below only takes
        # effect while the row is still the one that was read here.
        self.db.commit()
        try:
            previous = storage.download_bytes(old_key)
        except Exception as exc:
            raise HTTPException(503, "文件读取失败，请重试") from exc
        decode_text(previous)
        if self._stamped(old_key, old_time or created, previous) != revision:
            raise HTTPException(409, "文件已被修改，请保留草稿并重新打开文件后合并")
        key = f"file_versions/{file_id}/{uuid.uuid4().hex}"
        try:
            url = storage.upload_bytes(data, key)
        except Exception as exc:
            raise HTTPException(503, "保存失败，请重试") from exc
        changed = self.db.execute(
            update(Artifact)
            .where(
                Artifact.artifact_id == file_id,
                Artifact.deleted_at.is_(None),
                Artifact.storage_key == old_key,
                Artifact.updated_at.is_not_distinct_from(old_time),
            )
            .values(
                storage_key=key,
                storage_url=url,
                size_bytes=len(data),
                parsed_text=None,
                summary=None,
                parsed_at=None,
                parse_error=None,
                updated_at=utc_now(),
            ),
            execution_options={"synchronize_session": False},
        )
        if changed.rowcount != 1:
            self.db.rollback()
            try:
                storage.delete(key)
            except Exception as fallback_error:
                record_best_effort_failure('core.workspace.files.artifacts.text:save', fallback_error)
            raise HTTPException(409, "文件已被修改，请保留草稿并重新打开文件后合并")
        self.db.commit()
        discard_replaced(self.db, storage, old_key)
        self.db.refresh(artifact)
        return self._document(artifact, level, data)
