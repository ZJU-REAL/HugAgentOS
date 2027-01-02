"""The local skill folders sandboxes read: the shared one, and each user's view of it.

``store/local.py`` fills them. Deployments that mount object storage do not use them.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional

from core.foundation.harness.registry import run_capabilities
from core.foundation.harness.registry.host_runtime import local_publication
from core.workspace.sandbox.path_rules.resolution import current_rules

logger = logging.getLogger(__name__)

SHARED_LINK_NAME = ".skills_shared"


def get_sandbox_skills_dir() -> Path:
    """The folder of shared skills, created when missing."""
    explicit = os.getenv("SANDBOX_SKILLS_DIR", "").strip()
    storage = os.getenv("STORAGE_PATH", "").strip()
    folder = (
        Path(explicit).expanduser()
        if explicit
        else Path(storage or "/app/storage") / "sandbox_skills"
    )
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except Exception:  # noqa: BLE001
        if explicit or storage:
            raise
        folder = Path.home() / ".cache" / "hugagent" / "skills"
        folder.mkdir(parents=True, exist_ok=True)
    return folder.resolve()


def sync_builtin_skills_to_sandbox_dir() -> int:
    report = local_publication().rebuild_device_view()
    logger.info("[skills-sync] device view rebuilt → %s", report.view_dir)
    return len(report.linked) + len(report.relinked)


def _shared_link_target(name: str) -> Path:
    return Path("..") / SHARED_LINK_NAME / name


def _replace_symlink(link: Path, target: Path) -> None:
    tmp = link.with_name(f".{link.name}.relink-{os.getpid()}")
    if tmp.is_symlink():
        tmp.unlink()
    tmp.symlink_to(target, target_is_directory=True)
    os.replace(tmp, link)


def get_user_skills_root() -> Path:
    """The folder of all user views, holding a link to the shared skills they point through."""
    shared = get_sandbox_skills_dir()
    root = shared.parent / f"{shared.name}_u"
    root.mkdir(parents=True, exist_ok=True)

    if run_capabilities.has_run_capabilities():
        return root
    link, expected = root / SHARED_LINK_NAME, Path("..") / shared.name
    if link.is_symlink() and link.readlink() != expected:
        link.unlink()
    if not link.is_symlink():
        if link.exists():
            raise ValueError("Shared skill view link is occupied by an unmanaged directory")
        try:
            link.symlink_to(expected, target_is_directory=True)
        except FileExistsError:
            if not link.is_symlink() or link.readlink() != expected:
                raise
    return root


def get_user_skills_dir(user_id: Optional[str]) -> Optional[Path]:
    """One user's view folder; None for no user or an id that is not a plain folder name."""
    name = (user_id or "").strip()
    # A leading dot also covers "..", and SHARED_LINK_NAME.
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return None
    path = get_user_skills_root() / name
    if path.is_symlink():
        raise ValueError("User skill directory must not redirect to another directory")
    return path


def sync_user_skill_view(user_id: Optional[str]) -> Optional[Path]:
    """Make a user's view list every shared skill, as links beside their private folders."""
    view = get_user_skills_dir(user_id)
    if view is None:
        return None

    if run_capabilities.has_run_capabilities():
        local_publication().rebuild_user_view(user_id)
        return view
    view.mkdir(parents=True, exist_ok=True)
    shared = get_sandbox_skills_dir()
    wanted = {d.name for d in shared.iterdir() if d.is_dir()}
    have = {e.name for e in view.iterdir() if e.is_symlink()}
    for name in wanted - have:
        try:
            (view / name).symlink_to(_shared_link_target(name), target_is_directory=True)
        except FileExistsError:
            pass
    for name in have - wanted:
        (view / name).unlink()
    for name in have & wanted:
        if (view / name).readlink() != _shared_link_target(name):
            _replace_symlink(view / name, _shared_link_target(name))
    return view


def model_facing_skill_dir(skill_id: str, real_dir: str) -> str:
    return current_rules().skill_directory(skill_id, real_dir)
