"""Artifact management business logic."""

import logging
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, Mapping, Optional

from core.foundation.config.environment import deployment_environment
from core.foundation.db.engine import Base
from core.foundation.db.models import Artifact as ArtifactModel
from core.foundation.db.personal.file_names import check_name
from core.workspace.files import storage as object_storage
from core.workspace.files.artifacts.local_reference import is_local_file_ref
from core.workspace.files.artifacts.names import free_artifact_name
from core.workspace.files.artifacts.refs import infer_artifact_type, require_artifact_storage_key
from core.workspace.files.edition import artifact_scope_fields
from fastapi import HTTPException
from sqlalchemy import literal, select
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from core.workspace.projects.edition import ProjectScope

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Upload:
    """A file somebody brings in: whose it is, what it is called and where it belongs."""

    user_id: str
    filename: str
    mime_type: Optional[str] = None
    chat_id: Optional[str] = None
    folder_id: Optional[str] = None  # the personal folder; None is the root of My Space
    extra: Mapping[str, Any] = field(default_factory=dict)  # the row's metadata


@dataclass(frozen=True)
class StoredObject:
    """The stored bytes of an upload."""

    key: str
    url: str
    size: int


def artifact_upload_key(user_id: str, artifact_id: str, filename: str) -> str:
    """Canonical storage location for user uploads."""
    return f"{deployment_environment()}/{user_id}/user_uploads/{artifact_id}/{filename}"


def new_upload_id() -> str:
    return f"ua_{uuid.uuid4().hex[:16]}"


def new_upload_row(artifact_id: str, upload: Upload, stored: StoredObject) -> ArtifactModel:
    meta: Dict[str, Any] = {"source": "user_upload", **upload.extra}
    if meta.get("upload_fingerprint"):
        meta["upload_storage_key"] = stored.key
    return ArtifactModel(
        artifact_id=artifact_id,
        chat_id=upload.chat_id,
        user_id=upload.user_id,
        user_folder_id=upload.folder_id,
        type="other",
        title=upload.filename,
        filename=upload.filename,
        size_bytes=stored.size,
        mime_type=upload.mime_type or "application/octet-stream",
        storage_key=stored.key,
        storage_url=stored.url,
        extra_data=meta,
    )


def store_bytes_as_artifact(db: Session, upload: Upload, content: bytes) -> ArtifactModel:
    """Persist bytes and create one Artifact row, committed; the name must be free."""
    check_name(db, upload.user_id, upload.folder_id, upload.filename)
    artifact_id = new_upload_id()
    key = artifact_upload_key(upload.user_id, artifact_id, upload.filename)
    storage = object_storage.get_storage()
    stored = StoredObject(key, storage.upload_bytes(content, key), len(content))
    artifact = new_upload_row(artifact_id, upload, stored)
    db.add(artifact)
    try:
        db.commit()
    except BaseException:
        db.rollback()
        discard_object(storage, key)
        raise
    db.refresh(artifact)
    return artifact


def discard_object(storage: Any, storage_key: str) -> None:
    """Drop an object nothing refers to. Best effort: a leftover only takes up space."""
    try:
        storage.delete(storage_key)
    except Exception:
        logger.warning("Failed to delete unreferenced object %s", storage_key, exc_info=True)


def discard_replaced(db: Session, storage: Any, storage_key: str) -> None:
    """After a file's content was replaced and committed: drop the previous object.

    Any other row may hold the same key (a knowledge base document made from the file does), so
    every table that stores one is asked. ``artifacts/`` objects also belong to a record in the
    generated-file registry and stay.
    """
    if storage_key.startswith("artifacts/"):
        return
    try:
        referenced = any(
            db.execute(select(literal(1)).where(table.c.storage_key == storage_key).limit(1)).first()
            for table in Base.metadata.sorted_tables if "storage_key" in table.c
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.warning("Replaced object %s kept: its references could not be checked", storage_key, exc_info=True)
        return
    if not referenced:
        discard_object(storage, storage_key)


def persist_artifacts(
    db: Session,
    user_id: str,
    chat_id: str,
    collected: list,
    *,
    scope: Optional["ProjectScope"] = None,
    commit: bool = True,
    strict: bool = False,
) -> list[dict]:
    """Batch-insert pinned AI-generated artifacts into the Artifact table."""
    collected = [a for a in collected if not is_local_file_ref(a.get("file_id", ""))]
    if not collected:
        return []
    scope_fields = artifact_scope_fields(scope)
    all_fids = [a["file_id"] for a in collected if a.get("file_id")]
    existing_ids = (
        {r[0] for r in db.query(ArtifactModel.artifact_id).filter(ArtifactModel.artifact_id.in_(all_fids)).all()}
        if all_fids else set()
    )
    batch_names: set = set()
    inserted: list[dict] = []
    for art in collected:
        art_id = art.get("file_id", "")
        if not art_id or art_id in existing_ids:
            continue
        mime = art.get("mime_type", "application/octet-stream")
        try:
            storage_key = require_artifact_storage_key(art_id, art.get("storage_key"))
            filename = free_artifact_name(db, user_id, scope_fields, art.get("name", ""), batch_names, strict=strict)
            db.add(ArtifactModel(
                artifact_id=art_id, chat_id=chat_id, user_id=user_id,
                type=infer_artifact_type(mime), title=filename, filename=filename,
                size_bytes=max(art.get("size", 0) or 0, 1), mime_type=mime,
                storage_key=storage_key, storage_url=art.get("url", ""),
                extra_data={"source": "ai_generated", "tool_name": art.get("tool_name", "")},
                **scope_fields,
            ))
            existing_ids.add(art_id)
            inserted.append({**art, "filename": filename, "storage_key": storage_key})
        except Exception as e:
            if strict:
                if commit:
                    db.rollback()
                raise
            logger.warning("artifact_db_insert_failed: %s", e)
    try:
        db.commit() if commit else db.flush()
    except Exception as e:
        if strict or isinstance(e, HTTPException) or not commit:
            if commit:
                db.rollback()
            raise
        logger.warning("artifact_db_commit_failed: %s", e)
        db.rollback()
        return []
    return inserted
