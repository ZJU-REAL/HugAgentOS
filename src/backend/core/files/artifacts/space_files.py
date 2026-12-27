"""Artifacts that are files of a space.

A delivered cloud file has one copy: the file in the user's (or project's) space. Its artifact
row holds that file's own storage key, so the card in the chat, the web file manager and the
sandbox mount all open the same bytes, and whoever edits it edits it for everyone.

The sandbox path a file was generated at becomes a link to the space file (``sandbox_source`` in
the row's metadata; ``core.llm.tools.deliveries`` keeps the link).
"""

from __future__ import annotations

import logging
import mimetypes
import os
import posixpath
from typing import TYPE_CHECKING, Any, Optional
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.orm import Session

from core.config.environment import deployment_environment
from core.db.models import Artifact
from core.files.edition import artifact_name_target, artifact_scope_fields, artifact_space_scope
from core.files.spaces.access import SpaceGrant, resolve_grants
from core.infra.time import utc_now

if TYPE_CHECKING:
    from core.projects.edition import ProjectScope

logger = logging.getLogger(__name__)


def is_space_key(storage_key: Optional[str]) -> bool:
    return bool(storage_key) and str(storage_key).startswith(f"{deployment_environment()}/spaces/")


def object_stamp(info: Any) -> str:
    """Changes whenever the object is written: its etag, or size and time on local disks."""
    return info.etag or f"{info.size}:{info.modified_at.isoformat() if info.modified_at else ''}"


def _spaces(db: Session, actor: str) -> tuple[SpaceGrant, ...]:
    """The spaces the account can open; accounts without an identity of their own have none."""
    try:
        return resolve_grants(db, actor)
    except HTTPException:
        return ()


def _files(db: Session, actor: str) -> Any:
    from core.files.spaces.files import SpaceFiles
    from core.files.storage import get_storage

    return SpaceFiles(db, actor, get_storage())


def locate(db: Session, actor: str, storage_key: str) -> tuple[SpaceGrant, str]:
    """The space and path of a file the account can open now."""
    for grant in _spaces(db, actor):
        if storage_key.startswith(grant.prefix):
            return grant, storage_key[len(grant.prefix):]
    raise HTTPException(404, "文件不存在或无权访问")


def _item(row: Artifact, grant: SpaceGrant, path: str) -> dict:
    name = posixpath.basename(path)
    return {
        "file_id": row.artifact_id, "name": name, "mime_type": row.mime_type, "size": row.size_bytes,
        "url": f"/files/{row.artifact_id}", "storage_key": row.storage_key,
        "sandbox_path": f"{grant.mount_path}/{path}",
    }


def _ensure_row(
    db: Session, user_id: str, chat_id: Optional[str], grant: SpaceGrant, path: str, size: int, *,
    scope: Optional["ProjectScope"], file_id: Optional[str] = None, source: Optional[dict] = None,
) -> Artifact:
    from core.files.artifacts.refs import infer_artifact_type
    from core.files.artifacts.service import _free_artifact_name

    key = grant.key(path)
    row = db.query(Artifact).filter(
        Artifact.user_id == user_id, Artifact.storage_key == key, Artifact.deleted_at.is_(None),
    ).first()
    if row is None:
        name = posixpath.basename(path)
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        fields = artifact_scope_fields(artifact_space_scope(grant, scope))
        # The row's name only has to be free in the artifact table; what users see is the file's own.
        filename = _free_artifact_name(db, user_id, fields, name, set())
        row = Artifact(
            artifact_id=file_id or uuid4().hex, chat_id=chat_id, user_id=user_id,
            type=infer_artifact_type(mime), title=filename, filename=filename,
            mime_type=mime, storage_key=key, size_bytes=size,
            extra_data={"source": "ai_generated", "tool_name": "pin_to_workspace"}, **fields,
        )
        db.add(row)
    row.size_bytes = size
    if source:
        row.extra_data = {**(row.extra_data or {}), "sandbox_source": source}
    db.commit()
    return row


def mounted_file(
    db: Session, user_id: str, chat_id: Optional[str], sandbox_path: str, *,
    scope: Optional["ProjectScope"] = None, data: Optional[bytes] = None,
) -> tuple[bool, Optional[dict]]:
    """``(is in a space, item)`` for a path under a mounted space.

    ``data`` is what the sandbox sees; it is stored when the mount has not written it back yet.
    """
    grant = next((g for g in _spaces(db, user_id) if sandbox_path.startswith(g.mount_path + "/")), None)
    if grant is None:
        return False, None
    path = sandbox_path[len(grant.mount_path) + 1:]
    files = _files(db, user_id)
    if data is not None:
        files.write(grant.space_id, path, data)
    try:
        _, info = files.stat_file(grant.space_id, path)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        return True, None
    return True, _item(_ensure_row(db, user_id, chat_id, grant, path, info.size, scope=scope), grant, path)


def _sourced_rows(db: Session, user_id: str, chat_id: Optional[str]) -> list[Artifact]:
    if not chat_id:
        return []
    return [row for row in db.query(Artifact).filter(
        Artifact.user_id == user_id, Artifact.chat_id == chat_id, Artifact.deleted_at.is_(None),
    ) if (row.extra_data or {}).get("sandbox_source") and is_space_key(row.storage_key)]


def generated_file(
    db: Session, user_id: str, chat_id: Optional[str], session_id: Optional[str], sandbox_path: str, name: str,
) -> Optional[dict]:
    """The delivered file that was generated at ``sandbox_path`` in this chat under the same name."""
    for row in _sourced_rows(db, user_id, chat_id):
        source = row.extra_data["sandbox_source"]
        if (source["path"], source["session"], source["name"]) == (sandbox_path, session_id, name):
            return _item(row, *locate(db, user_id, row.storage_key))
    return None


def links(db: Session, user_id: str, chat_id: Optional[str], session_id: Optional[str]) -> list[tuple[str, str]]:
    """``(sandbox path, space file)`` pairs that this sandbox session keeps linked."""
    pairs = []
    for row in _sourced_rows(db, user_id, chat_id):
        source = row.extra_data["sandbox_source"]
        if source.get("linked") and source["session"] == session_id:
            grant, path = locate(db, user_id, row.storage_key)
            pairs.append((source["path"], f"{grant.mount_path}/{path}"))
    return pairs


def mark_linked(db: Session, file_id: str) -> None:
    row = db.get(Artifact, file_id)
    source = (row.extra_data or {}).get("sandbox_source") if row is not None else None
    if source:
        row.extra_data = {**row.extra_data, "sandbox_source": {**source, "linked": True}}
        db.commit()


def write_file(db: Session, user_id: str, file_id: str, data: bytes) -> None:
    """Replace the content of a delivered file, whichever space it is in."""
    row = db.get(Artifact, file_id)
    grant, path = locate(db, user_id, row.storage_key)
    _files(db, user_id).write(grant.space_id, path, data)
    row.size_bytes, row.updated_at = len(data), utc_now()
    db.commit()


def _delivery_location(db: Session, scope: Optional["ProjectScope"]) -> tuple[str, str]:
    if scope is None:
        return "personal", ""
    from core.db.models.project import Project
    from core.files.spaces.projects import project_location

    project = db.get(Project, scope.project_id)
    if project is None:
        raise HTTPException(404, "项目不存在")
    space, path, _ = project_location(db, project)
    return space, path


def publish(
    db: Session, user_id: str, chat_id: Optional[str], item: dict, *,
    scope: Optional["ProjectScope"] = None, session_id: Optional[str] = None,
) -> Optional[dict]:
    """Move a registered file into the space the conversation delivers to.

    ``None`` when the account has no file space; the registered file itself is then delivered.
    """
    from core.db.personal_file_names import numbered_names
    from core.files.artifacts.store import move_artifact

    grants = {grant.space_id: grant for grant in _spaces(db, user_id)}
    if not grants:
        return None
    space, directory = _delivery_location(db, scope)
    if space not in grants:
        raise HTTPException(403, "无权写入项目文件目录")
    grant, files, name = grants[space], _files(db, user_id), posixpath.basename(item["name"])
    plain = posixpath.join(directory, name)
    if not files.occupied(space, plain):
        # A card left by a file that was removed from inside the sandbox must not come back to life.
        forget(db, grant, plain)
        db.commit()
    if grant.kind != "personal":
        # Members share these names: a second file of the same name is refused, not numbered.
        owner, folder_id, check_name = artifact_name_target(user_id, artifact_scope_fields(artifact_space_scope(grant, scope)), False)
        check_name(db, owner, folder_id, name)
    path = next((
        p for p in (posixpath.join(directory, c) for c in numbered_names(name)) if not files.occupied(space, p)
    ), None)
    if path is None:
        raise HTTPException(409, "空间中同名文件过多，请更换文件名")
    size, local_path = item.get("size") or 0, item.get("path")
    if local_path and os.path.isfile(local_path):
        with open(local_path, "rb") as handle:
            files.write(space, path, handle.read())
    else:
        files.copy_from(space, path, item["storage_key"], size)
    src_path = (item.get("metadata") or {}).get("src_path")
    source = {"path": src_path, "session": session_id, "name": item["name"]} if src_path else None
    try:
        row = _ensure_row(db, user_id, chat_id, grant, path, size, scope=scope, file_id=item["file_id"], source=source)
    except Exception:
        db.rollback()
        files.storage.delete(grant.key(path))  # no card would open it
        raise
    move_artifact(item, row.storage_key)
    return {**_item(row, grant, path), "source_path": src_path}


# ── Kept in step by the space's own file operations (core.files.spaces.files) ──


def _rows_of(grant: SpaceGrant) -> Any:
    return (Artifact.user_id if grant.kind == "personal" else getattr(Artifact, f"{grant.kind}_id")) == grant.owner_id


def follow_move(db: Session, grant: SpaceGrant, source: str, destination: str, *, directory: bool = False) -> None:
    """Cards of a moved or renamed file go with it, now that the storage has it at ``destination``.

    The caller commits, so its own rows change together with these.
    """
    old, new = grant.key(source), grant.key(destination)
    if not directory:
        db.execute(update(Artifact).where(_rows_of(grant), Artifact.storage_key == old).values(storage_key=new))
        return
    for row in db.query(Artifact).filter(_rows_of(grant), Artifact.storage_key.startswith(old + "/", autoescape=True)):
        row.storage_key = new + row.storage_key[len(old):]


def forget(db: Session, grant: SpaceGrant, path: str, *, directory: bool = False) -> None:
    """The file is gone, and so are the cards that open it. The caller commits."""
    key = grant.key(path)
    match = Artifact.storage_key.startswith(key + "/", autoescape=True) if directory else Artifact.storage_key == key
    db.execute(
        update(Artifact).where(_rows_of(grant), match, Artifact.deleted_at.is_(None)).values(deleted_at=utc_now())
    )
