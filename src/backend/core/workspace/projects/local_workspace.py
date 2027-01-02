"""Resolve an explicit local project scope without changing process-global cwd."""

import os
from pathlib import Path

from core.foundation.config import local_mode
from fastapi import HTTPException


def project_directory(scope, *, validate=True) -> str:
    raw = str(scope.local_path or "").strip()
    if not raw or not Path(raw).expanduser().is_absolute():
        raise ValueError("本地项目未配置有效的绝对路径，请重新绑定项目文件夹")
    root = Path(raw).expanduser().resolve()
    if validate and (not root.is_dir() or not os.access(root, os.R_OK | os.X_OK)):
        raise ValueError(f"本地项目目录不存在或不可访问，请恢复目录或重新绑定：{root}")
    return str(root)


def local_scope_error(scope, access):
    """Reject a stale local scope after deletion or rebinding; never switch an active run.

    ``access`` holds the stored binding; the folder itself is checked live.
    Returns the tool error payload, or None when the scope is still current.
    """
    try:
        if access.kind != "local" or not access.local_path:
            raise HTTPException(409, "本地项目绑定已失效，请重新打开项目会话")
        expected = project_directory(scope)
        if str(Path(access.local_path).expanduser().resolve()) != expected:
            raise HTTPException(409, "本地项目路径已变更，请重新打开项目会话")
    except (HTTPException, ValueError, OSError) as exc:
        return {
            "error": str(getattr(exc, "detail", exc)),
            "status": getattr(exc, "status_code", 409),
        }
    return None


def child_project_context(runtime, *, builtin=False):
    """Keep local cwd for custom children without inheriting unrelated context."""
    context = runtime.get("project_ctx")
    if builtin or (context and context.get("project_api_scope")):
        return context

    if local_mode.local_mode_enabled() and context and context.get("project_is_local"):
        return {key: value for key, value in context.items() if key.startswith("project_")}
    if context and context.get("project_id") and "project_environment_config" in context:
        # Environment constraints are inherited even when conversation/file
        # context remains isolated for a custom cloud subagent.
        return {
            key: context[key]
            for key in ("project_id", "project_environment_config", "project_environment_effective")
            if key in context
        }
    return None
