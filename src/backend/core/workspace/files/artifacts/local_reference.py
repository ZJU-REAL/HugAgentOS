"""Live references to files on the user's own machine: a local project's, or a session's own.

Only the desktop has them. A reference names the file where it is; every use of one checks the
project binding, the folder boundary and the machine's permissions again, which is why this module
alone in ``core.workspace.files`` asks ``core.workspace.projects`` and ``core.workspace.sandbox``.
"""

from __future__ import annotations

import mimetypes
import os
import tempfile
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from core.foundation.config import local_mode
from core.foundation.config import settings as config
from core.foundation.db import engine as db_engine
from core.foundation.harness.registry import host_runtime
from core.foundation.infra.time import utc_now
from core.workspace.files.artifacts import store
from fastapi import HTTPException

PREFIX = "lpf_"
_SOURCE = "local_project_reference"


def is_local_file_ref(file_id: str) -> bool:
    return isinstance(file_id, str) and file_id.startswith(PREFIX)


def is_registered_reference(item: dict) -> bool:
    """Whether a registry record is a reference rather than a file of its own."""
    return (item.get("metadata") or {}).get("source") == _SOURCE


def _authorized_project(db, project_id: str, user_id: str, *, write: bool):
    from core.workspace.projects.source import ProjectSourceService

    return ProjectSourceService(db).authorized_project(project_id, user_id, write=write)


def _project_root(project) -> Path:
    raw = ((project.extra_data or {}).get("local") or {}).get("path")
    if project.kind != "local" or not raw:
        raise HTTPException(404, "本地项目不存在")
    root = Path(raw).expanduser().resolve()
    if not root.is_dir():
        raise HTTPException(404, "本地项目文件夹不存在")
    return root


def _session_root(session_id: str) -> Path:
    from core.workspace.sandbox.path_rules.resolution import workspace_directory

    return Path(workspace_directory(session_id)).resolve()


def project_file_path(path: str, scope, user_id: str | None, session_id: str | None = None) -> str:
    from core.workspace.sandbox.path_rules.resolution import to_physical_path

    return to_physical_path(path, user_id, session_id=session_id, scope=scope)


def _require_read(source: Path) -> None:
    from core.workspace.sandbox.permissions.tickets import require_local_path_permission

    require_local_path_permission(str(source), "read")


def _allows_live_access(
    path: str, user_id: str, action: str = "read", chat_id: str | None = None
) -> bool:
    from core.workspace.sandbox.path_rules.paths import WORKSPACE
    from core.workspace.sandbox.permissions.account import resolve_work_approval_mode
    from core.workspace.sandbox.permissions.evaluator import evaluate_local_path
    from core.workspace.sandbox.permissions.tickets import CURRENT_PERMISSION_TICKET

    try:
        mode = resolve_work_approval_mode(user_id, chat_id)
    except ValueError:
        return False  # A revoked client-session lease never falls back to the account.
    grants, policy = host_runtime.security_for_gate(mode)
    verdict = evaluate_local_path(
        path,
        intent=action,
        grants=grants,
        policy=policy,
        workspace_root=WORKSPACE,
        platform="windows" if os.name == "nt" else "posix",
    )
    ticket = CURRENT_PERMISSION_TICKET.get()
    return verdict.decision == "allow" or bool(
        ticket and ticket.active and ticket.authorizes_path(path, action)
    )


def _build_reference_item(
    identity: str, source: Path, size: int, name: str, metadata: dict
) -> dict:
    return {
        "file_id": PREFIX + uuid5(NAMESPACE_URL, identity).hex,
        "name": name.strip() or source.name,
        "mime_type": mimetypes.guess_type(source.name)[0] or "application/octet-stream",
        "size": size,
        "path": str(source),
        "created_at": utc_now().isoformat(),
        "metadata": {"source": _SOURCE, **metadata},
    }


def is_project_file_path(path: str, scope) -> bool:
    if not scope or not scope.is_local or not scope.local_path:
        return False
    root = Path(scope.local_path).expanduser().resolve()
    source = Path(path).expanduser()
    return source.absolute().is_relative_to(root) or source.resolve().is_relative_to(root)


def reference_project_file(path: str, *, scope, user_id: str, name: str = "") -> dict:
    if not local_mode.local_mode_enabled() or not scope or not scope.is_local or not user_id:
        raise HTTPException(400, "仅本机项目支持按文件路径交付")
    with db_engine.SessionLocal() as db:
        root = _project_root(_authorized_project(db, scope.project_id, user_id, write=False))
        if not scope.local_path or root != Path(scope.local_path).expanduser().resolve():
            raise HTTPException(409, "项目目录已变更，请重新打开会话")
        source = Path(path).expanduser()
        source = (source if source.is_absolute() else root / source).resolve()
        if not source.is_relative_to(root):
            raise HTTPException(403, "文件必须位于当前本机项目目录内")
        if not source.is_file():
            raise HTTPException(404, "文件已移动或删除")
        _require_read(source)
        relative = source.relative_to(root).as_posix()
        item = _build_reference_item(
            f"{user_id}\0{scope.project_id}\0{root}\0{relative}",
            source,
            source.stat().st_size,
            name,
            {
                "user_id": user_id,
                "project_id": scope.project_id,
                "project_root": str(root),
                "relative_path": relative,
            },
        )
    store.write_record(item)
    return item


def reference_local_file(
    path: str, *, scope, user_id: str, session_id: str | None, name: str = ""
) -> dict:
    if not local_mode.local_mode_enabled():
        raise HTTPException(400, "仅本机模式支持按文件路径交付")
    if not user_id:
        raise HTTPException(401, "交付文件需要登录")
    if is_project_file_path(path, scope):
        return reference_project_file(path, scope=scope, user_id=user_id, name=name)
    source = Path(path).expanduser().resolve()
    root = _session_root(session_id) if session_id else None
    if root is None or not source.is_relative_to(root):
        raise HTTPException(403, "文件必须位于当前会话工作目录或绑定的本机项目目录内")
    _require_read(source)
    if not source.is_file():
        raise HTTPException(404, "文件已移动或删除")
    size = source.stat().st_size
    if size > config.settings.sandbox.artifact_max_bytes:
        raise HTTPException(413, "文件超过交付大小限制")
    relative = source.relative_to(root).as_posix()
    item = _build_reference_item(
        f"{user_id}\0session\0{session_id}\0{root}\0{relative}",
        source,
        size,
        name,
        {
            "reference_kind": "session",
            "user_id": user_id,
            "session_id": session_id,
            "session_root": str(root),
            "relative_path": relative,
        },
    )
    store.write_local_record(item)
    return item


def _resolve_under_root(
    item: dict, root: Path, expected_root: str, *, chat_id: str | None = None
) -> dict | None:
    meta = item["metadata"]
    if str(root) != expected_root:
        return None
    source = (root / meta["relative_path"]).resolve()
    if not source.is_relative_to(root) or not source.is_file():
        return None
    if not _allows_live_access(str(source), meta["user_id"], chat_id=chat_id):
        return None
    return {**item, "path": str(source), "size": source.stat().st_size}


def _resolve_project_reference(item: dict) -> dict | None:
    meta = item["metadata"]
    with db_engine.SessionLocal() as db:
        project = _authorized_project(db, meta["project_id"], meta["user_id"], write=False)
        return _resolve_under_root(item, _project_root(project), meta["project_root"])


def _resolve_session_reference(item: dict) -> dict | None:
    meta = item["metadata"]
    root = _session_root(meta["session_id"])
    return _resolve_under_root(item, root, meta["session_root"], chat_id=meta["session_id"])


def resolve_reference(item: dict) -> dict | None:
    """The referenced file as it is now, or None when it may no longer be opened.

    Checks the live binding and the symlink boundary on every read, open and preview.
    """
    if not local_mode.local_mode_enabled():
        return None
    session = item["metadata"].get("reference_kind") == "session"
    try:
        return (_resolve_session_reference if session else _resolve_project_reference)(item)
    except (HTTPException, KeyError, OSError, ValueError):
        return None


def authorized_reference(file_id: str, user_id: str | None) -> dict | None:
    if not user_id or not is_local_file_ref(file_id):
        return None
    item = store.load_record(file_id)
    if item is None or not is_registered_reference(item):
        return None
    item = resolve_reference(item)
    return item if item and item["metadata"].get("user_id") == user_id else None


def overwrite_reference(file_id: str, user_id: str, content: bytes, db) -> dict:
    item = authorized_reference(file_id, user_id)
    if not item:
        raise HTTPException(404, "文件不存在或无权访问")
    if item["metadata"].get("reference_kind") != "session":
        _authorized_project(db, item["metadata"]["project_id"], user_id, write=True)
    source = Path(item["path"])
    if not _allows_live_access(str(source), user_id, "write", item["metadata"].get("session_id")):
        raise HTTPException(403, "项目文件夹未授权写入，请在本地权限中调整")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=source.parent, prefix=".canvas-save-", delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(source.stat().st_mode)
        current = authorized_reference(file_id, user_id)
        if not current or current["path"] != str(source):
            raise HTTPException(409, "文件位置已变更，请重新打开")
        host_runtime.snapshot(str(source))
        os.replace(temporary, source)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return {
        "file_id": file_id,
        "name": item["name"],
        "size": len(content),
        "mime_type": item["mime_type"],
        "download_url": f"/files/{file_id}",
    }
