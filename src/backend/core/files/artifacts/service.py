"""Artifact management business logic."""

import logging
import uuid
from typing import TYPE_CHECKING, Any, Dict, Optional

from sqlalchemy import literal, select
from sqlalchemy.orm import Session

from core.config.environment import deployment_environment
from core.db.models import Artifact as ArtifactModel
from core.files.artifacts.refs import infer_artifact_type, require_artifact_storage_key
from core.files.edition import artifact_name_target, artifact_scope_fields

if TYPE_CHECKING:
    from core.projects.edition import ProjectScope

logger = logging.getLogger(__name__)


def artifact_upload_key(user_id: str, artifact_id: str, filename: str) -> str:
    """Canonical storage location for user uploads."""
    return f"{deployment_environment()}/{user_id}/user_uploads/{artifact_id}/{filename}"


def store_bytes_as_artifact(
    db: Session,
    *,
    user_id: str,
    content: bytes,
    filename: str,
    mime_type: Optional[str] = None,
    chat_id: Optional[str] = None,
    user_folder_id: Optional[str] = None,
    source: str = "user_upload",
    parsed_text: Optional[str] = None,
    extra: Optional[Dict[str, Any]] = None,
    artifact_id: Optional[str] = None,
    commit: bool = True,
) -> ArtifactModel:
    """Persist bytes and create one Artifact row."""
    from core.db.personal_file_names import check_name
    from core.files.storage import get_storage

    check_name(db, user_id, user_folder_id, filename)
    artifact_id = artifact_id or f"ua_{uuid.uuid4().hex[:16]}"
    storage_key = artifact_upload_key(user_id, artifact_id, filename)
    storage = get_storage()
    storage_url = storage.upload_bytes(content, storage_key)
    artifact = new_upload_row(
        artifact_id=artifact_id, user_id=user_id, chat_id=chat_id, user_folder_id=user_folder_id,
        filename=filename, size=len(content), mime_type=mime_type, storage_key=storage_key,
        storage_url=storage_url, parsed_text=parsed_text, extra={"source": source, **(extra or {})},
    )
    db.add(artifact)
    if not commit:
        db.flush()  # the caller's transaction decides, and it removes the object if it fails
        return artifact
    try:
        db.commit()
    except BaseException:
        db.rollback()
        discard_object(storage, storage_key)
        raise
    db.refresh(artifact)
    return artifact


def new_upload_row(
    *, artifact_id: str, user_id: str, chat_id: Optional[str], user_folder_id: Optional[str], filename: str,
    size: int, mime_type: Optional[str], storage_key: str, storage_url: str, extra: Dict[str, Any],
    parsed_text: Optional[str] = None,
) -> ArtifactModel:
    meta: Dict[str, Any] = {"source": "user_upload", **extra}
    if meta.get("upload_fingerprint"):
        meta["upload_storage_key"] = storage_key
    return ArtifactModel(
        artifact_id=artifact_id, chat_id=chat_id, user_id=user_id, user_folder_id=user_folder_id,
        type="other", title=filename, filename=filename, size_bytes=size,
        mime_type=mime_type or "application/octet-stream",
        storage_key=storage_key, storage_url=storage_url,
        parsed_text=parsed_text or None, extra_data=meta,
    )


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
    from core.db.engine import Base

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


def _free_artifact_name(
    db: Session, user_id: str, fields: dict, filename: str, batch: set, *, strict: bool = False,
) -> str:
    """First free ``name`` / ``name (1).ext``… in the target folder."""
    from fastapi import HTTPException
    from core.db.personal_file_names import conflict, numbered_names

    target = artifact_name_target(user_id, fields, strict)
    if target is None:
        return filename
    owner, folder_id, check_name = target
    used: set = set()
    if owner == user_id:  # a personal space: one lookup finds the numbers in use
        from core.files.artifacts.names import personal_names_like

        used = personal_names_like(db, owner, folder_id, filename)
    for candidate in numbered_names(filename):
        key = (check_name, owner, folder_id, candidate)
        if key in batch or candidate in used:
            continue
        try:
            check_name(db, owner, folder_id, candidate)
        except HTTPException as error:
            if error.status_code != 409:
                raise
            continue
        batch.add(key)
        if candidate != filename:
            logger.info("artifact_name_renamed: %s -> %s", filename, candidate)
        return candidate
    raise conflict()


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
    from core.files.artifacts.local_reference import is_local_file_ref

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
            filename = _free_artifact_name(db, user_id, scope_fields, art.get("name", ""), batch_names, strict=strict)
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
        from fastapi import HTTPException

        if strict or isinstance(e, HTTPException) or not commit:
            if commit:
                db.rollback()
            raise
        logger.warning("artifact_db_commit_failed: %s", e)
        db.rollback()
        return []
    return inserted
