"""Artifacts that are files of a space.

A delivered cloud file has one copy: the file in the user's (or project's) space. Its artifact
row holds that file's own storage key, so the card in the chat, the web file manager and the
sandbox mount all open the same bytes, and whoever edits it edits it for everyone.

The sandbox path a file was generated at becomes a link to the space file (``sandbox_source`` in
the row's metadata; ``core.agent.tools.sandbox.deliveries`` keeps the link).
"""

from __future__ import annotations

import mimetypes
import os
import posixpath
from dataclasses import dataclass
from typing import TYPE_CHECKING, Optional
from uuid import uuid4

from core.foundation.db.models import Artifact, Project
from core.foundation.db.personal.file_names import numbered_names
from core.foundation.infra.time import utc_now
from core.workspace.files import storage as object_storage
from core.workspace.files.artifacts.names import free_artifact_name
from core.workspace.files.artifacts.refs import infer_artifact_type
from core.workspace.files.artifacts.space_rows import forget, in_a_space
from core.workspace.files.artifacts.store import move_artifact
from core.workspace.files.edition import (
    artifact_name_target,
    artifact_scope_fields,
    artifact_space_scope,
)
from core.workspace.files.spaces.access import SpaceGrant, resolve_grants
from core.workspace.files.spaces.files import SpaceFiles
from core.workspace.files.spaces.projects import project_location
from fastapi import HTTPException
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from core.workspace.projects.edition import ProjectScope


@dataclass(frozen=True)
class _Delivery:
    """For whom a file is delivered: the account, its chat and the project the chat is in."""

    user_id: str
    chat_id: Optional[str]
    scope: Optional["ProjectScope"]

    def fields(self, grant: SpaceGrant) -> dict:
        """The scope columns of a row for a file of this space."""
        return artifact_scope_fields(artifact_space_scope(grant, self.scope))


@dataclass(frozen=True)
class _SpaceFile:
    grant: SpaceGrant
    path: str
    size: int

    @property
    def name(self) -> str:
        return posixpath.basename(self.path)


def _spaces(db: Session, actor: str) -> tuple[SpaceGrant, ...]:
    """The spaces the account can open; accounts without an identity of their own have none."""
    try:
        return resolve_grants(db, actor)
    except HTTPException:
        return ()


def _files(db: Session, actor: str) -> SpaceFiles:
    return SpaceFiles(db, actor, object_storage.get_storage())


def locate(db: Session, actor: str, storage_key: str) -> tuple[SpaceGrant, str]:
    """The space and path of a file the account can open now."""
    return _locate_in(_spaces(db, actor), storage_key)


def _locate_in(spaces: tuple[SpaceGrant, ...], storage_key: str) -> tuple[SpaceGrant, str]:
    for grant in spaces:
        if storage_key.startswith(grant.prefix):
            return grant, storage_key[len(grant.prefix) :]
    raise HTTPException(404, "文件不存在或无权访问")


def _item(row: Artifact, grant: SpaceGrant, path: str) -> dict:
    name = posixpath.basename(path)
    return {
        "file_id": row.artifact_id, "name": name, "mime_type": row.mime_type, "size": row.size_bytes,
        "url": f"/files/{row.artifact_id}", "storage_key": row.storage_key,
        "sandbox_path": f"{grant.mount_path}/{path}",
    }


def _ensure_row(
    db: Session,
    to: _Delivery,
    file: _SpaceFile,
    *,
    file_id: Optional[str] = None,
    source: Optional[dict] = None,
) -> Artifact:
    key = file.grant.key(file.path)
    row = (
        db.query(Artifact)
        .filter(
            Artifact.user_id == to.user_id,
            Artifact.storage_key == key,
            Artifact.deleted_at.is_(None),
        )
        .first()
    )
    if row is None:
        mime = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        fields = to.fields(file.grant)
        # The row's name only has to be free in the artifact table; what users see is the file's own.
        filename = free_artifact_name(db, to.user_id, fields, file.name, set())
        row = Artifact(
            artifact_id=file_id or uuid4().hex,
            chat_id=to.chat_id,
            user_id=to.user_id,
            type=infer_artifact_type(mime),
            title=filename,
            filename=filename,
            mime_type=mime,
            storage_key=key,
            size_bytes=file.size,
            extra_data={"source": "ai_generated", "tool_name": "pin_to_workspace"},
            **fields,
        )
        db.add(row)
    row.size_bytes = file.size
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
    row = _ensure_row(db, _Delivery(user_id, chat_id, scope), _SpaceFile(grant, path, info.size))
    return True, _item(row, grant, path)


def _sourced_rows(db: Session, user_id: str, chat_id: Optional[str]) -> list[Artifact]:
    """The chat's files in a space that were generated in a sandbox, and still say where."""
    if not chat_id:
        return []
    rows = db.query(Artifact).filter(
        Artifact.user_id == user_id,
        Artifact.chat_id == chat_id,
        Artifact.deleted_at.is_(None),
        in_a_space(Artifact.storage_key),
    )
    return [row for row in rows if (row.extra_data or {}).get("sandbox_source")]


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
    pairs, spaces = [], _spaces(db, user_id)
    for row in _sourced_rows(db, user_id, chat_id):
        source = row.extra_data["sandbox_source"]
        if source.get("linked") and source["session"] == session_id:
            grant, path = _locate_in(spaces, row.storage_key)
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
    grants = {grant.space_id: grant for grant in _spaces(db, user_id)}
    if not grants:
        return None
    space, directory = _delivery_location(db, scope)
    if space not in grants:
        raise HTTPException(403, "无权写入项目文件目录")
    to, grant, files = _Delivery(user_id, chat_id, scope), grants[space], _files(db, user_id)
    path = _free_path(db, to, grant, files, directory, posixpath.basename(item["name"]))
    size, local_path = item.get("size") or 0, item.get("path")
    if local_path and os.path.isfile(local_path):
        with open(local_path, "rb") as handle:
            files.write(space, path, handle.read())
    else:
        files.copy_from(space, path, item["storage_key"], size)
    src_path = (item.get("metadata") or {}).get("src_path")
    source = (
        {"path": src_path, "session": session_id, "name": item["name"]} if src_path else None
    )
    try:
        file = _SpaceFile(grant, path, size)
        row = _ensure_row(db, to, file, file_id=item["file_id"], source=source)
    except Exception:
        db.rollback()
        files.storage.delete(grant.key(path))  # no card would open it
        raise
    move_artifact(item, row.storage_key)
    return {**_item(row, grant, path), "source_path": src_path}


def _free_path(
    db: Session, to: _Delivery, grant: SpaceGrant, files: SpaceFiles, directory: str, name: str
) -> str:
    """Where a new file called ``name`` goes in the directory, numbered when the name is taken."""
    plain = posixpath.join(directory, name)
    if not files.occupied(grant.space_id, plain):
        # A card left by a file that was removed from inside the sandbox must not come back to life.
        forget(db, grant, plain)
        db.commit()
    if grant.kind != "personal":
        # Members share these names: a second file of the same name is refused, not numbered.
        owner, folder_id, check_name = artifact_name_target(to.user_id, to.fields(grant), False)
        check_name(db, owner, folder_id, name)
    for candidate in numbered_names(name):
        path = posixpath.join(directory, candidate)
        if not files.occupied(grant.space_id, path):
            return path
    raise HTTPException(409, "空间中同名文件过多，请更换文件名")
