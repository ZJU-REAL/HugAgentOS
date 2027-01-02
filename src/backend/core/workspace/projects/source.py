"""Authorized reads and writes of mounted project files."""

from __future__ import annotations

import fnmatch
import hashlib
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Optional

from core.foundation.auth.capabilities import enforce_upload_limit
from core.foundation.config import local_mode
from core.foundation.db import engine as db_engine
from core.foundation.db.write_locks import reserve_sqlite_writer
from core.foundation.db.models import Project
from core.workspace.files import edition
from core.workspace.files import storage as object_storage
from core.workspace.files.spaces.leases import space_lock
from core.workspace.files.spaces.projects import (
    project_entries,
    project_location,
    source_key,
    source_path,
)
from core.workspace.files.spaces.tree import ensure_parents_of
from core.workspace.files.storage.entries import validate_key
from core.workspace.files.storage.parallel import each
from core.workspace.projects import capacity
from core.workspace.projects.access import live_project, permission_level
from core.workspace.projects.constants import AGENTS_FILENAME
from core.workspace.projects.instructions import decode_instructions, mark_file_managed
from core.workspace.projects.local_workspace import local_scope_error
from fastapi import HTTPException
from sqlalchemy.orm import Session

_MAX_SNAPSHOT_BYTES = 30 * 1024 * 1024


@dataclass(frozen=True)
class ProjectScopeAccess:
    """Stored facts a tool's project scope is checked against.

    ``level`` is "none" for a missing, deleted or inaccessible project;
    ``matches`` says the mounted project space is still the one the scope was
    opened on; ``local_path`` is a local project's bound folder.
    """

    level: str
    matches: bool = False
    kind: Optional[str] = None
    local_path: Optional[str] = None


@dataclass(frozen=True)
class ProjectScopeVerdict:
    """One tool call's project scope outcome for reads and for writes.

    Error values are the ``{"error", "status"}`` payloads tools return as-is.
    """

    scope: Any
    actor: str
    read_error: Optional[dict] = None
    write_error: Optional[dict] = None

    def covers(self, scope, actor) -> bool:
        return self.scope == scope and self.actor == (actor or "")

    def error(self, *, write: bool = False) -> Optional[dict]:
        return self.write_error if write else self.read_error


def _scope_error(message: str, status: int) -> dict:
    return {"error": message, "status": status}


def scope_verdict(scope, actor, access: ProjectScopeAccess) -> ProjectScopeVerdict:
    """Apply the scope rules to stored facts; a local folder is checked live."""
    actor = actor or ""
    writable = access.level in ("edit", "admin")
    if scope.is_local:
        if not local_mode.local_mode_enabled():
            error = _scope_error("本地项目只能在本机模式下操作", 403)
            return ProjectScopeVerdict(scope, actor, error, error)
        if access.level == "none":
            error = _scope_error("项目不存在或无权访问", 404)
            return ProjectScopeVerdict(scope, actor, error, error)
        located = local_scope_error(scope, access)
        return ProjectScopeVerdict(
            scope, actor, located, located if writable else _scope_error("当前项目只读", 403)
        )
    if access.level == "none":
        error = _scope_error("项目不存在或无权访问", 403)
        return ProjectScopeVerdict(scope, actor, error, error)
    moved = None if access.matches else _scope_error("项目空间已变更，请重新打开项目会话后再操作", 409)
    return ProjectScopeVerdict(
        scope, actor, moved, moved if writable else _scope_error("当前项目只读", 403)
    )


def read_scope_access(scope, actor: str) -> ProjectScopeAccess:
    """Stored project access for a tool's scope, in its own session (blocking)."""
    with db_engine.SessionLocal() as db:
        return ProjectSourceService(db).scope_access(scope, actor or "")


class ProjectSourceService:
    def __init__(self, db: Session):
        self.db = db

    def scope_access(self, scope, actor: str) -> ProjectScopeAccess:
        """Facts for checking a tool's scope. Read-only: takes no locks."""
        project = live_project(self.db, scope.project_id)
        level = permission_level(self.db, actor, project)
        if level == "none":
            return ProjectScopeAccess("none")
        return ProjectScopeAccess(
            level,
            matches=edition.matches_scope(project, scope),
            kind=project.kind,
            local_path=((project.extra_data or {}).get("local") or {}).get("path"),
        )

    def authorized_project(self, project_id: str, actor: str, *, write: bool, lock: bool = True):
        """``lock=False`` checks write access without taking the project's row lock, for a caller that
        goes on to wait for the account's space lock: writers take that one first."""
        lock = write and lock
        if lock:
            reserve_sqlite_writer(self.db)
        query = (
            self.db.query(Project)
            .filter(
                Project.project_id == project_id,
                Project.deleted_at.is_(None),
            )
            .populate_existing()
        )
        if lock:
            query = query.with_for_update()
        project = query.first()
        level = permission_level(self.db, actor, project)
        if level == "none":
            raise HTTPException(404, "项目不存在或无权访问")
        if write and level not in ("edit", "admin"):
            raise HTTPException(403, "当前项目只读")
        return project

    def snapshot(
        self, project_id: str, actor: str, *, lock: bool = False,
        relative_root: str = "", exclude_patterns: frozenset[str] = frozenset(),
    ) -> list[tuple[str, bytes]]:
        project = self.authorized_project(project_id, actor, write=False)
        try:
            prefix = validate_key(relative_root, directory=True)
        except ValueError as exc:
            raise HTTPException(400, "源码目录必须是项目内相对路径") from exc
        storage = object_storage.get_storage()
        selected, size = [], 0
        for entry in project_entries(self.db, project, storage):
            if not entry["name"].startswith(prefix):
                continue
            name = entry["name"][len(prefix):]
            if any(fnmatch.fnmatchcase(part, pattern)
                   for part in PurePosixPath(name).parts for pattern in exclude_patterns):
                continue
            size += entry["size_bytes"]
            if size > _MAX_SNAPSHOT_BYTES:
                raise HTTPException(413, "项目源码超过大小限制")
            selected.append((name, entry["storage_key"]))
        return each(lambda item: (item[0], storage.download_bytes(item[1])), selected)

    def read_bytes(self, project_id: str, actor: str, path: str) -> tuple[bytes, str]:
        project = self.authorized_project(project_id, actor, write=False)
        storage = object_storage.get_storage()
        key = source_key(self.db, project, path)
        info = storage.stat_object(key)
        if info is None or info.is_directory:
            raise HTTPException(404, "源码文件不存在")
        return storage.download_bytes(key), path

    def read(self, project_id: str, actor: str, path: str) -> dict:
        data, artifact_id = self.read_bytes(project_id, actor, path)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HTTPException(415, "该文件不是 UTF-8 文本") from exc
        return {"path": path, "content": text,
                "revision": hashlib.sha256(data).hexdigest(), "artifact_id": artifact_id}

    def write_files(
        self, project_id: str, actor: str, files: list[tuple[str, bytes]],
        *, revisions: dict[str, str] | None = None,
    ) -> list[dict]:
        """Store the files, or none of them when one is refused.

        ``revisions`` are the versions the caller read, by path ("" for a file it saw missing).
        """
        with space_lock(actor, engine=self.db.get_bind()):
            self.db.expire_all()
            project = self.authorized_project(project_id, actor, write=True)
            storage = object_storage.get_storage()
            used = capacity.capacity_used(self.db, project)
            location = project_location(self.db, project)
            targets = [
                _Target(path, location.root + source_path(path), data) for path, data in files
            ]
            sizes = _existing_sizes(storage, location.space_root, targets)
            # Same per-file cap as the user's uploads (role / team / user permission).
            largest = max((len(target.data) for target in targets), default=0)
            enforce_upload_limit(
                self.db, actor, "my_space_upload_limit_mb", largest, "项目源码"
            )
            seen = set()
            for target in targets:
                if target.key in seen:
                    raise HTTPException(400, "源码包包含重复路径")
                seen.add(target.key)
                if target.path == AGENTS_FILENAME:
                    decode_instructions(target.data)
                    mark_file_managed(project)
                if revisions is not None:
                    exists = sizes[target.key] is not None
                    target.require_revision(storage, revisions.get(target.path), exists)
                used += len(target.data) - (sizes[target.key] or 0)
                if used > capacity.capacity_limit():
                    raise HTTPException(413, "项目空间容量不足")
            result = each(lambda target: target.store(storage), targets)
            self.db.commit()
            return result


@dataclass(frozen=True)
class _Target:
    """One file of a write: its path in the project, where that is stored and the new content."""

    path: str
    key: str
    data: bytes

    def require_revision(self, storage, expected: Optional[str], exists: bool) -> None:
        actual = hashlib.sha256(storage.download_bytes(self.key)).hexdigest() if exists else ""
        if expected != actual:
            raise HTTPException(409, "源码已修改，请重新读取后再保存")

    def store(self, storage) -> dict:
        url = storage.upload_bytes(self.data, self.key)
        return {
            "path": self.path,
            "artifact_id": "",
            "revision": hashlib.sha256(self.data).hexdigest(),
            "storage_key": self.key,
            "download_url": url,
        }


def _existing_sizes(storage, space_root: str, targets: list[_Target]) -> dict[str, Optional[int]]:
    """Size of the file at each key, None when there is none; 409 when a folder is in the way."""

    def size(key: str) -> Optional[int]:
        existing = storage.stat_object(key)
        if (existing and existing.is_directory) or storage.list_directory(
            key + "/", limit=1
        ).entries:
            raise HTTPException(409, "源码路径已有文件夹")
        return existing.size if existing else None

    keys = list(dict.fromkeys(target.key for target in targets))
    ensure_parents_of(storage, space_root, keys)
    return dict(zip(keys, each(size, keys)))
