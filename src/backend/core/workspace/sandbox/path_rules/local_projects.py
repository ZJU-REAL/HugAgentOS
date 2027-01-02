"""Desktop local-project workspace mounting; only called by the desktop local backend.

The host sandbox works out of one workspace root (``SCRIPT_RUNNER_WORKSPACE``). A local
project, a real folder on the user's computer, is linked there as ``local/<slug>`` (a
symlink, or a directory junction on Windows), so every access lands in the real folder.
"""

from __future__ import annotations

import os
import stat
import subprocess
from datetime import datetime, timezone
from typing import Optional

from core.foundation.infra.host_os.proc import no_window_kwargs


def _workspace_root() -> str:
    # Read lazily so tests / callers can override SCRIPT_RUNNER_WORKSPACE.
    return os.getenv("SCRIPT_RUNNER_WORKSPACE", "/workspace")


def local_link_path(slug: str, *, workspace_root: Optional[str] = None) -> str:
    """The in-sandbox path a local project is mounted at: ``<root>/local/<slug>``."""
    root = workspace_root or _workspace_root()
    return os.path.join(root, "local", slug)


def _is_junction(path: str) -> bool:
    """Recognize Windows directory junctions, including Python 3.11 runtimes."""
    if os.name != "nt":
        return False
    try:
        return getattr(os.lstat(path), "st_reparse_tag", None) == stat.IO_REPARSE_TAG_MOUNT_POINT
    except OSError:
        return False


def ensure_local_project_link(
    slug: str, real_path: str, *, workspace_root: Optional[str] = None
) -> str:
    """Make ``<root>/local/<slug>`` point at ``real_path`` (idempotent) and return the link.

    Raises ``ValueError`` when the folder is gone; the caller then asks for re-authorization.
    """
    if not slug:
        raise ValueError("local project slug is required")
    real = os.path.abspath(os.path.expanduser((real_path or "").strip()))
    if not real or not os.path.isdir(real):
        raise ValueError(f"本地项目文件夹不存在或不可访问：{real_path}")

    link = local_link_path(slug, workspace_root=workspace_root)
    os.makedirs(os.path.dirname(link), exist_ok=True)

    junction = _is_junction(link)
    if os.path.islink(link) or junction:
        if os.path.normcase(os.path.realpath(link)) == os.path.normcase(os.path.realpath(real)):
            return link
        if junction:
            os.rmdir(link)
        else:
            os.unlink(link)
    elif os.path.exists(link):
        # A real dir/file squatting the slug name — refuse rather than clobber.
        raise ValueError(f"工作区中 {link} 已被占用，无法挂载本地项目")

    try:
        os.symlink(real, link)
    except (OSError, NotImplementedError) as exc:  # pragma: no cover - platform
        # Windows without symlink privilege → junction fallback.
        if os.name == "nt":
            _windows_junction(link, real)
        else:
            raise ValueError(f"无法挂载本地项目目录：{exc}") from exc
    return link


def _windows_junction(link: str, real: str) -> None:  # pragma: no cover - Windows only
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", link, real],
        check=True,
        capture_output=True,
        **no_window_kwargs(),
    )


def list_local_files(real_path: str, *, limit: int = 2000) -> list[dict]:
    """File entries ``{name, path, size, mtime}`` of a local project folder.

    ``path`` is relative with POSIX separators. Dotfiles and VCS/dependency directories are
    skipped, and ``limit`` keeps a huge folder from stalling or flooding the context.
    """
    root = os.path.abspath(os.path.expanduser((real_path or "").strip()))
    if not root or not os.path.isdir(root):
        return []
    skip_dirs = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", ".idea", ".vscode"}
    out: list[dict] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs and not d.startswith(".")]
        for fn in filenames:
            if fn.startswith("."):
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                info = os.stat(full)
                size = info.st_size
                mtime = datetime.fromtimestamp(info.st_mtime, tz=timezone.utc).isoformat()
            except OSError:
                size = 0
                mtime = None
            out.append({"name": fn, "path": rel, "size": size, "mtime": mtime})
            if len(out) >= limit:
                return out
    return out


__all__ = [
    "local_link_path",
    "ensure_local_project_link",
    "list_local_files",
]
