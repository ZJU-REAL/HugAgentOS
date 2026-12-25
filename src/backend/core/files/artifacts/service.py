"""Artifact management business logic."""

import logging
import os
import uuid
from typing import TYPE_CHECKING, Any, Dict, Optional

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
    storage_url = get_storage().upload_bytes(content, storage_key)
    meta: Dict[str, Any] = {"source": source, **(extra or {})}
    if meta.get("upload_fingerprint"):
        meta["upload_storage_key"] = storage_key
    artifact = ArtifactModel(
        artifact_id=artifact_id, chat_id=chat_id, user_id=user_id, user_folder_id=user_folder_id,
        type="other", title=filename, filename=filename, size_bytes=len(content),
        mime_type=mime_type or "application/octet-stream",
        storage_key=storage_key, storage_url=storage_url,
        parsed_text=parsed_text or None, extra_data=meta,
    )
    db.add(artifact)
    if commit:
        db.commit()
        db.refresh(artifact)
    else:
        db.flush()
    return artifact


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
    for candidate in numbered_names(filename):
        key = (check_name, owner, folder_id, candidate)
        if key in batch:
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


def _delivery_location(db: Session, scope: Optional["ProjectScope"]) -> tuple[str, str]:
    if scope is None:
        return "personal", ""
    from core.db.models.project import Project
    from core.files.spaces.projects import project_location

    project = db.get(Project, scope.project_id)
    if project is None:
        raise ValueError("项目不存在")
    space, path, _ = project_location(db, project)
    return space, path


def copy_deliverables_to_space(
    db: Session, user_id: str, delivered: list, *, scope: Optional["ProjectScope"] = None,
) -> list[dict]:
    """Copy newly pinned deliverables into the target file space; return ``[{file_id, error}]`` failures."""
    from core.config.local_mode import local_mode_enabled

    if not delivered or local_mode_enabled():
        return []
    from fastapi import HTTPException
    from core.db.personal_file_names import numbered_names
    from core.files.spaces.access import resolve_grants
    from core.files.spaces.files import SpaceFiles
    from core.files.storage import get_storage

    try:
        grants = resolve_grants(db, user_id)
    except HTTPException:
        return []
    if not grants:
        return []
    mounts = tuple(g.mount_path.rstrip("/") + "/" for g in grants)
    try:
        space, directory = _delivery_location(db, scope)
    except (HTTPException, ValueError) as exc:
        logger.warning("deliverable_space_location_failed: %s", getattr(exc, "detail", exc))
        return [{"file_id": a.get("file_id"), "error": "项目未绑定文件目录，未保存到空间"} for a in delivered]

    files = SpaceFiles(db, user_id, get_storage())
    failures: list[dict] = []
    for art in delivered:
        src_path = str(art.get("src_path") or "")
        if src_path and src_path.startswith(mounts):
            continue
        try:
            name = next(
                c for c in numbered_names(art["filename"])
                if not files.occupied(space, f"{directory}/{c}" if directory else c)
            )
            path = f"{directory}/{name}" if directory else name
            local_path = art.get("local_path")
            if local_path and os.path.isfile(local_path):
                with open(local_path, "rb") as handle:
                    files.write(space, path, handle.read())
            else:
                files.copy_from(space, path, art["storage_key"], max(art.get("size", 0) or 0, 1))
        except (HTTPException, OSError, StopIteration, KeyError) as exc:
            logger.warning("deliverable_space_copy_failed: %s", type(exc).__name__)
            failures.append({"file_id": art.get("file_id"), "error": exc.detail if isinstance(exc, HTTPException) else "保存到空间失败"})
    return failures
