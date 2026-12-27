"""Authorized reads and writes of mounted project files."""

from __future__ import annotations

import fnmatch
import hashlib
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Optional

from core.auth.edition import resolve_project_permission
from core.db.models import Project
from core.projects.files import ProjectFileService
from core.files.storage import get_storage
from fastapi import HTTPException
from sqlalchemy.orm import Session


def reserve_sqlite_writer(db: Session) -> None:
    """SQLite has no row locks; reserve its writer before reading a write baseline."""
    if db.get_bind().dialect.name == "sqlite":
        connection = db.connection()
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")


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
        from core.config.local_mode import local_mode_enabled
        from core.projects.local_workspace import local_scope_error

        if not local_mode_enabled():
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
    from core.db.engine import SessionLocal

    with SessionLocal() as db:
        return ProjectSourceService(db).scope_access(scope, actor or "")


class ProjectSourceService:
    def __init__(self, db: Session):
        self.db = db

    def scope_access(self, scope, actor: str) -> ProjectScopeAccess:
        """Facts for checking a tool's scope. Read-only: takes no locks."""
        project = (
            self.db.query(Project)
            .filter(Project.project_id == scope.project_id, Project.deleted_at.is_(None))
            .first()
        )
        level = resolve_project_permission(self.db, actor, project) if project else "none"
        if level == "none":
            return ProjectScopeAccess("none")
        return ProjectScopeAccess(
            level,
            matches=ProjectFileService.matches_scope(project, scope),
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
        level = resolve_project_permission(self.db, actor, project) if project else "none"
        if level == "none":
            raise HTTPException(404, "项目不存在或无权访问")
        if write and level not in ("edit", "admin"):
            raise HTTPException(403, "当前项目只读")
        return project

    def snapshot(
        self, project_id: str, actor: str, *, lock: bool = False,
        relative_root: str = "", exclude_patterns: frozenset[str] = frozenset(),
    ) -> list[tuple[str, bytes]]:
        from core.files.spaces.projects import project_entries
        from core.files.storage.entries import validate_key
        project = self.authorized_project(project_id, actor, write=False)
        try:
            prefix = validate_key(relative_root, directory=True)
        except ValueError as exc:
            raise HTTPException(400, "源码目录必须是项目内相对路径") from exc
        storage = get_storage()
        selected, size = [], 0
        for entry in project_entries(self.db, project, storage):
            if not entry["name"].startswith(prefix):
                continue
            name = entry["name"][len(prefix):]
            if any(fnmatch.fnmatchcase(part, pattern)
                   for part in PurePosixPath(name).parts for pattern in exclude_patterns):
                continue
            size += entry["size_bytes"]
            if size > 30 * 1024 * 1024:
                raise HTTPException(413, "项目源码超过大小限制")
            selected.append((name, entry["storage_key"]))
        from core.files.storage.parallel import each
        return each(lambda item: (item[0], storage.download_bytes(item[1])), selected)

    def read_bytes(self, project_id: str, actor: str, path: str) -> tuple[bytes, str]:
        from core.files.spaces.projects import source_key
        project = self.authorized_project(project_id, actor, write=False)
        storage = get_storage()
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
        from core.files.spaces.leases import space_lock
        from core.files.spaces.projects import project_location, source_path
        from core.files.spaces.tree import ensure_parents_of
        from core.files.storage.parallel import each
        with space_lock(actor, engine=self.db.get_bind()):
            self.db.expire_all()
            project = self.authorized_project(project_id, actor, write=True)
            storage = get_storage()
            total = ProjectFileService(self.db).capacity_used(project)
            prepared, seen = [], set()
            root = project_location(self.db, project)[2]
            keys = [root + source_path(path) for path, _ in files]
            ensure_parents_of(storage, keys)

            def existing_size(key):
                """Size of the file at ``key``, None when there is none."""
                existing = storage.stat_object(key)
                if (existing and existing.is_directory) or storage.list_directory(key + "/", limit=1).entries:
                    raise HTTPException(409, "源码路径已有文件夹")
                return existing.size if existing else None

            unique = list(dict.fromkeys(keys))
            sizes = dict(zip(unique, each(existing_size, unique)))
            known = {key: size for key, size in sizes.items() if size is not None}
            # Same per-file cap as the user's uploads (role / team / user permission).
            from core.auth.capabilities import enforce_upload_limit
            enforce_upload_limit(self.db, actor, "my_space_upload_limit_mb",
                                 max((len(data) for _, data in files), default=0), "项目源码")
            for key, (path, data) in zip(keys, files):
                if key in seen:
                    raise HTTPException(400, "源码包包含重复路径")
                seen.add(key)
                if path == "AGENTS.md":
                    from core.projects.instructions import _decode
                    _decode(data)
                    project.instructions = None
                    project.extra_data = {**(project.extra_data or {}), "agents_file_managed": True}
                if revisions is not None:
                    old = storage.download_bytes(key) if key in known else None
                    actual = hashlib.sha256(old).hexdigest() if old is not None else ""
                    if revisions.get(path) != actual:
                        raise HTTPException(409, "源码已修改，请重新读取后再保存")
                total += len(data) - known.get(key, 0)
                if total > ProjectFileService.capacity_limit():
                    raise HTTPException(413, "项目空间容量不足")
                prepared.append((path, key, data))

            def upload(item):
                path, key, data = item
                url = storage.upload_bytes(data, key)
                return {"path": path, "artifact_id": "",
                        "revision": hashlib.sha256(data).hexdigest(),
                        "storage_key": key, "download_url": url}

            result = each(upload, prepared)
            self.db.commit()
            return result
