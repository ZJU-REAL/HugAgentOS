"""Configuration for multi-source skill loading."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SkillSourceConfig:
    """Configuration for a skill source."""

    name: str  # Human-readable name (e.g., "built-in", "user", "project")
    root_dir: Path  # Root directory containing skill folders
    priority: int  # Priority for conflict resolution (higher = higher priority)
    enabled: bool = True  # Whether this source is enabled


def get_default_skill_sources() -> List[SkillSourceConfig]:
    """Skill sources in priority order (lowest first).

    - built-in (0): ``extensions/skills/default/``, shipped with the code;
    - admin (75): the ``admin_skills`` table, i.e. every skill written through the
      product (admin console, marketplace, plugins, users' own). ``root_dir`` is
      unused: these skills live in the database and object storage;
    - cloud (150, desktop app only): skills synced from the cloud into the
      capability store.
    """
    from core.harness.registry.run_capabilities import has_run_capabilities

    sources: List[SkillSourceConfig] = [
        SkillSourceConfig(name="built-in", root_dir=_builtin_skills_dir(), priority=0),
        SkillSourceConfig(name="admin", root_dir=Path("/db/admin_skills"), priority=75),
    ]
    if has_run_capabilities():
        from core.harness.registry.local_publication import local_publication

        sources.append(
            SkillSourceConfig(name="cloud", root_dir=local_publication().skill_root(), priority=150)
        )
    return sources


def get_enabled_skill_sources() -> List[SkillSourceConfig]:
    """Get only enabled skill sources.

    Returns:
        List of enabled SkillSourceConfig in priority order.
    """
    return [src for src in get_default_skill_sources() if src.enabled]


def sandbox_skills_path() -> Path:
    """共享技能目录的路径——只算不建。

    ``get_sandbox_skills_dir`` 会顺带创建目录；只想知道"它叫什么"的调用方不该为此
    承担一次写盘（也不该在写不了时被迫吞异常、悄悄换成另一个路径）。
    """
    explicit = os.getenv("SANDBOX_SKILLS_DIR", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    storage = os.getenv("STORAGE_PATH", "").strip() or "/app/storage"
    return Path(storage) / "sandbox_skills"


def get_sandbox_skills_dir() -> Path:
    """Host-backed directory holding the files of every **shared** skill.

    Used by sandboxes that cannot mount object storage (Script Runner, Cube,
    Kubernetes ``sync`` mode, API-key sandboxes), which ``store.local`` keeps in
    line with the published skills, and by the desktop capability store.
    Private skills go to their owner's dir instead (``get_user_skills_dir``) —
    see the layout note further down — and both surface inside the sandbox at
    the one path ``/workspace/skills/<id>``.

    Defaults under the storage volume (``$STORAGE_PATH/sandbox_skills``, which
    maps to ``$HOST_STORAGE_PATH/sandbox_skills`` on the host) so the OpenSandbox
    server can bind it — the same plumbing myspace uses. Override with
    ``SANDBOX_SKILLS_DIR``. Falls back to ``~/.cache`` only when the storage dir
    isn't writable (e.g. local unit tests outside Docker).

    The returned directory is always created — this is the single place that
    ensures it exists, so callers (loader materialize, the volume builder, the
    startup sync) don't each re-guard.
    """
    explicit = os.getenv("SANDBOX_SKILLS_DIR", "").strip()
    candidate = sandbox_skills_path()
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        return candidate.resolve()
    except Exception:  # noqa: BLE001 — non-Docker/local fallback
        if explicit or os.getenv("STORAGE_PATH", "").strip():
            raise
        fallback = Path.home() / ".cache" / "hugagent" / "skills"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback.resolve()


def sync_builtin_skills_to_sandbox_dir() -> int:
    """Desktop app: rebuild the device view of the capability store at startup.

    Built-ins are linked to the shipped bundle, nothing is copied. The server
    publishes skills to object storage instead (``skills.store``).
    """
    from core.harness.registry.local_publication import local_publication

    report = local_publication().rebuild_device_view()
    logger.info("[skills-sync] device view rebuilt → %s", report.view_dir)
    return len(report.linked) + len(report.relinked)


# ── 技能文件在沙箱里的两层布局 ────────────────────────────────────────────
# 没有对象存储挂载的沙箱（Script Runner、Cube、K8s sync、API Key）用本地目录：
# 公共技能放共享目录 get_sandbox_skills_dir()，私有技能放各自的用户目录
# get_user_skills_dir(uid)，由 skills.store.local 按发布指纹同步。用户目录就是视图：
# 公共技能以相对软链 ``<id> -> ../.skills_shared/<id>`` 出现在里面，模型只认
# /workspace/skills。别人的私有技能（含 secrets.json）不在这个视图里，也不复制文件。
# 挂载对象存储的 OpenSandbox 不用这些目录，见 skills.store.layout。
SHARED_LINK_NAME = ".skills_shared"
_RESERVED_VIEW_NAMES = frozenset({SHARED_LINK_NAME})


def _shared_link_target(name: str) -> Path:
    """Relative target of a user view's link to one shared skill."""
    return Path("..") / SHARED_LINK_NAME / name


def _replace_symlink(link: Path, target: Path) -> None:
    """Atomically point ``link`` at ``target`` (a reader never sees it missing)."""
    tmp = link.with_name(f".{link.name}.relink-{os.getpid()}")
    if tmp.is_symlink():
        tmp.unlink()
    tmp.symlink_to(target, target_is_directory=True)
    os.replace(tmp, link)


def get_user_skills_root() -> Path:
    """Root holding every user's private skill dir + skill view; sibling of the shared dir."""
    shared = get_sandbox_skills_dir()
    root = shared.parent / f"{shared.name}_u"
    root.mkdir(parents=True, exist_ok=True)
    from core.harness.registry.run_capabilities import has_run_capabilities

    if has_run_capabilities():
        # Desktop store: user views link straight into the store, no shared hop.
        return root
    link = root / SHARED_LINK_NAME
    expected = Path("..") / shared.name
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
    """Return a user id usable as a directory name, or "" when it isn't one."""
    value = (user_id or "").strip()
    if not value or value in (".", "..") or value in _RESERVED_VIEW_NAMES:
        return ""
    if "/" in value or "\\" in value or value.startswith("."):
        return ""
    return value


def get_user_skills_dir(user_id: Optional[str]) -> Optional[Path]:
    """The mounted-into-the-sandbox skill dir of one user, or None for an unusable id."""
    name = _safe_dir_name(user_id)
    if not name:
        return None
    path = get_user_skills_root() / name
    if path.is_symlink():
        raise ValueError("User skill directory must not redirect to another directory")
    return path


def sync_user_skill_view(user_id: Optional[str]) -> Optional[Path]:
    """Refresh one user's skill view and return the dir to mount at /workspace/skills.

    The view holds the user's own private skill dirs (real, written there by the
    loader) plus one relative symlink per shared skill. Only the symlinks are
    maintained here: added shared skills get a link, removed ones lose theirs.
    Costs one listdir plus a handful of symlink calls (no file is copied), so it
    is cheap enough to run on every sandbox creation.
    """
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
        except FileExistsError:  # a real dir of the same name wins (private skill)
            pass
    for name in have - wanted:
        (view / name).unlink()
    for name in have & wanted:
        # Links from an older layout (or a hand-edited view) point elsewhere.
        if (view / name).readlink() != _shared_link_target(name):
            _replace_symlink(view / name, _shared_link_target(name))
    return view


def purge_skill_sandbox_files(skill_id: str) -> bool:
    """Remove a deleted skill's materialized files, returning True when something was removed.

    Deleting a skill used to only delete its database row, leaving the files it
    was materialized into on disk — and those are mounted into sandboxes, so the
    scripts (and, for a market skill installed with credentials, secrets.json)
    of a deleted skill stayed readable. Every skill deletion path must call this.

    Built-in skills are skipped: their directory is a startup copy of the
    git-tracked bundle shared by all users, not owned by the deleted row. The
    owner is not needed — a skill id is unique, so we clear it from the shared
    dir and from every user dir.
    """
    skill_id = (skill_id or "").strip()
    if not skill_id or "/" in skill_id or "\\" in skill_id or skill_id.startswith("."):
        return False
    if (_builtin_skills_dir() / skill_id).is_dir():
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
    """Return the directory visible to this deployment's execution tools."""
    from core.sandbox.workspace.resolution import path_rules

    return path_rules().skill_directory(skill_id, real_dir)
