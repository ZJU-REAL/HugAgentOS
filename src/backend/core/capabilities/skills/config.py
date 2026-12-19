"""Configuration for multi-source skill loading and sandbox skill view layout."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger(__name__)

SHARED_LINK_NAME = ".skills_shared"
_RESERVED_VIEW_NAMES = frozenset({SHARED_LINK_NAME})


@dataclass(frozen=True)
class SkillSourceConfig:
    name: str
    root_dir: Path
    priority: int
    enabled: bool = True


def get_default_skill_sources() -> List[SkillSourceConfig]:
    from core.harness.registry.run_capabilities import has_run_capabilities

    sources = [
        SkillSourceConfig(name="built-in", root_dir=_builtin_skills_dir(), priority=0),
        SkillSourceConfig(name="admin", root_dir=Path("/db/admin_skills"), priority=75),
    ]
    if has_run_capabilities():
        from core.harness.registry.local_publication import local_publication

        sources.append(SkillSourceConfig(name="cloud", root_dir=local_publication().skill_root(), priority=150))
    return sources


def get_enabled_skill_sources() -> List[SkillSourceConfig]:
    return [src for src in get_default_skill_sources() if src.enabled]


def sandbox_skills_path() -> Path:
    explicit = os.getenv("SANDBOX_SKILLS_DIR", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    return Path(os.getenv("STORAGE_PATH", "").strip() or "/app/storage") / "sandbox_skills"


def get_sandbox_skills_dir() -> Path:
    explicit = os.getenv("SANDBOX_SKILLS_DIR", "").strip()
    candidate = sandbox_skills_path()
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        return candidate.resolve()
    except Exception:  # noqa: BLE001
        if explicit or os.getenv("STORAGE_PATH", "").strip():
            raise
        fallback = Path.home() / ".cache" / "hugagent" / "skills"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback.resolve()


def sync_builtin_skills_to_sandbox_dir() -> int:
    from core.harness.registry.local_publication import local_publication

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
    shared = get_sandbox_skills_dir()
    root = shared.parent / f"{shared.name}_u"
    root.mkdir(parents=True, exist_ok=True)
    from core.harness.registry.run_capabilities import has_run_capabilities

    if has_run_capabilities():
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


def _safe_dir_name(user_id: Optional[str]) -> str:
    value = (user_id or "").strip()
    if not value or value in (".", "..") or value in _RESERVED_VIEW_NAMES or "/" in value or "\\" in value or value.startswith("."):
        return ""
    return value


def get_user_skills_dir(user_id: Optional[str]) -> Optional[Path]:
    name = _safe_dir_name(user_id)
    if not name:
        return None
    path = get_user_skills_root() / name
    if path.is_symlink():
        raise ValueError("User skill directory must not redirect to another directory")
    return path


def sync_user_skill_view(user_id: Optional[str]) -> Optional[Path]:
    view = get_user_skills_dir(user_id)
    if view is None:
        return None
    from core.harness.registry.run_capabilities import has_run_capabilities

    if has_run_capabilities():
        from core.harness.registry.local_publication import local_publication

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


def purge_skill_sandbox_files(skill_id: str) -> bool:
    skill_id = (skill_id or "").strip()
    if not skill_id or "/" in skill_id or "\\" in skill_id or skill_id.startswith(".") or (_builtin_skills_dir() / skill_id).is_dir():
        return False
    from core.harness.registry.run_capabilities import has_run_capabilities

    if has_run_capabilities():
        from core.harness.registry.local_publication import local_publication

        removed = local_publication().remove_local_skill(skill_id)
        local_publication().rebuild_views(None)
        return removed

    from core.capabilities.skills.store.files import remove_entry
    from core.capabilities.skills.store.local import publication_lock

    with publication_lock():
        removed = False
        roots = [get_sandbox_skills_dir()] + [
            d for d in get_user_skills_root().iterdir() if d.is_dir() and not d.is_symlink()
        ]
        for root in roots:
            target = root / skill_id
            if target.exists() or target.is_symlink():
                remove_entry(target)
                removed = True
        return removed


def _builtin_skills_dir() -> Path:
    from core.capabilities.skills.store.sources import builtin_root

    return builtin_root()


def model_facing_skill_dir(skill_id: str, real_dir: str) -> str:
    from core.sandbox.workspace.resolution import path_rules

    return path_rules().skill_directory(skill_id, real_dir)
