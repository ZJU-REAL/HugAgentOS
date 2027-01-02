"""Pack a sandbox site directory and unpack a publish archive."""

from __future__ import annotations

import inspect
import io
import logging
import os
import tarfile
import uuid
from pathlib import Path
from typing import List, Optional, Tuple

from features.sites.constants import MAX_SITE_FILE_BYTES, MAX_SITE_TOTAL_BYTES, SITE_SOURCE_EXCLUDES

logger = logging.getLogger(__name__)
MAX_PACK_BYTES = 40 * 1024 * 1024


def resolve_project_context(chat_id: str, user_id: str):
    if not chat_id:
        return None, None
    from core.foundation.auth.edition import resolve_project_permission
    from core.foundation.config.local_mode import local_mode_enabled
    from core.foundation.db.engine import SessionLocal
    from core.foundation.db.models import ChatSession, Project
    from core.workspace.files.edition import source_directory
    from core.workspace.projects.edition import build_project_ctx
    from core.workspace.sandbox.path_rules.resolution import to_physical_path
    from fastapi import HTTPException

    with SessionLocal() as db:
        chat = db.get(ChatSession, chat_id)
        if chat is None or not chat.project_id:
            return None, None
        if chat.user_id != user_id:
            raise HTTPException(403, "发布站点需要使用自己的项目会话")
        project = db.get(Project, chat.project_id)
        if project is None or project.deleted_at is not None:
            raise HTTPException(409, "站点源码项目不存在")
        if resolve_project_permission(db, user_id, project) not in ("edit", "admin"):
            raise HTTPException(403, "当前项目不允许编辑或发布站点")
        if project.kind == "local":
            if not local_mode_enabled():
                raise HTTPException(403, "本地项目站点仅在本机模式下可发布")
            raw = ((project.extra_data or {}).get("local") or {}).get("path")
            if not isinstance(raw, str) or not raw or not os.path.isabs(raw) or not (root := Path(raw).resolve()).is_dir():
                raise HTTPException(409, "本地项目文件夹不存在或不可访问")
            return project.project_id, str(root)
        folder = (build_project_ctx(db, project.project_id) or {}).get("project_folder_name")
        if not folder:
            raise HTTPException(409, "源码项目未绑定有效空间文件夹")
        return project.project_id, source_directory(project) or to_physical_path(f"/myspace/{folder}", user_id)


async def pack_and_fetch_dir(
    src: str, _sess: Optional[str], user_id: str, *, extra_excludes: Tuple[str, ...] = (),
) -> Tuple[Optional[List[Tuple[str, bytes]]], Optional[str]]:
    import core.workspace.sandbox.directory_archive as directory_archive
    from core.workspace.sandbox import (
        ProcessRequest,
        SandboxConnectError,
        SandboxError,
        get_sandbox_provider,
    )
    from core.workspace.sandbox.path_rules.resolution import workspace_directory

    provider = get_sandbox_provider()
    archive_name = f".__site_pack_{uuid.uuid4().hex}.tgz"
    archive_path = os.path.join(workspace_directory(_sess), archive_name)
    request = ProcessRequest(
        script_content=inspect.getsource(directory_archive),
        params={
            "source": src, "archive_name": archive_path, "excludes": [*SITE_SOURCE_EXCLUDES, *extra_excludes],
            "max_files": None, "max_file_bytes": MAX_SITE_FILE_BYTES,
            "max_total_bytes": MAX_SITE_TOTAL_BYTES, "max_archive_bytes": MAX_PACK_BYTES,
        },
        script_name=archive_name + ".py", language="python", session_id=_sess, user_id=user_id, timeout=60,
    )
    try:
        result = await provider.run_to_completion(request)
        if result.exit_code:
            return None, f"打包目录失败（{src}）: {result.stderr or result.stdout}"
        data = await provider.get_file(_sess, archive_path, user_id=user_id)
        return (safe_extract_tar(data), None) if data else (None, "站点发布包为空")
    except (SandboxError, SandboxConnectError, tarfile.TarError, ValueError) as exc:
        return None, f"站点打包失败: {exc}"
    finally:
        try:
            cleanup = await provider.run_to_completion(ProcessRequest(
                script_content=f"from pathlib import Path\nfor path in {(archive_path,)!r}:\n    Path(path).unlink(missing_ok=True)\n",
                script_name="_site_cleanup.py", language="python", session_id=_sess, user_id=user_id, timeout=15,
            ))
            if cleanup.exit_code:
                logger.error("site archive cleanup failed: %s", cleanup.stderr)
        except (SandboxError, SandboxConnectError):
            logger.exception("site archive cleanup transport failed")


def safe_extract_tar(data: bytes) -> List[Tuple[str, bytes]]:
    if len(data) > MAX_PACK_BYTES:
        raise ValueError("站点发布包过大")
    files: List[Tuple[str, bytes]] = []
    seen, total = set(), 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        for member in tf:
            if not member.isreg():
                continue
            name = member.name
            while name.startswith("./"):
                name = name[2:]
            if not name or name.startswith("/") or ".." in name.split("/"):
                raise ValueError("非法站点文件路径")
            if name in seen or "\\" in name:
                raise ValueError("重复或非法站点文件路径")
            seen.add(name)
            total += member.size
            if member.size > MAX_SITE_FILE_BYTES or total > MAX_SITE_TOTAL_BYTES:
                raise ValueError("站点解包后大小超限")
            if (fobj := tf.extractfile(member)) is not None:
                files.append((name, fobj.read()))
    return files
