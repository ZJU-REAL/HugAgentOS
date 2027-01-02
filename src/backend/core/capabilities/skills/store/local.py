"""Local skill folders for sandboxes that cannot mount object storage.

Script Runner, Cube, Kubernetes ``sync`` mode and API-key sandboxes read skills
from local disk: shared skills in ``sandbox_skills/``, each user's private
skills and view in ``sandbox_skills_u/<uid>/``. Each local folder records the
fingerprint it was written from, so bringing them in line costs one small
database query; only changed skills are fetched, from object storage (or from
the source while their publication is still pending).
"""
from __future__ import annotations

import logging
import os
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Optional

from core.capabilities.skills.local_folders import (
    get_sandbox_skills_dir,
    get_user_skills_dir,
    get_user_skills_root,
    sync_user_skill_view,
)
from core.capabilities.skills.store import files as skill_files
from core.capabilities.skills.store import layout, sources
from core.capabilities.skills.store.read import published_files
from core.foundation.db.revisions import capability_revision
from core.foundation.harness.registry import run_capabilities
from core.foundation.harness.registry.host_runtime import local_publication
from core.foundation.infra.host_os.file_lock import locked as file_lock
from core.workspace.files import storage as object_storage
from core.workspace.files.storage.parallel import each

logger = logging.getLogger(__name__)

STAMP = ".hugagent-fingerprint"

_thread_lock = threading.RLock()
_held = threading.local()


@contextmanager
def publication_lock():
    """Serialize writers of the local skill folders across threads and processes."""
    with _thread_lock:
        if getattr(_held, "held", False):
            yield
            return
        root = get_sandbox_skills_dir()
        with file_lock(root.parent / f".{root.name}.publication.lock"):
            _held.held = True
            try:
                yield
            finally:
                _held.held = False


def _stamp(folder: Path) -> str:
    try:
        return (folder / STAMP).read_text(encoding="utf-8")
    except OSError:
        return ""


def _fetch(skill_id: str, source: sources.Source) -> tuple[dict[str, bytes], str]:
    published = None if source.builtin else published_files(skill_id, source)
    if published is not None:
        storage = object_storage.get_storage()
        prefix = layout.skill_prefix(skill_id, source.owner)
        contents = each(lambda name: storage.download_bytes(prefix + name), published)
        return dict(zip(published, contents)), source.fingerprint
    files, fingerprint, _owner = source.load()
    return files, fingerprint


def _write(target: Path, files: dict[str, bytes], fingerprint: str) -> None:
    """Replace ``target`` with exactly ``files``; a failure leaves the old folder intact."""
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f".{target.name}.", dir=target.parent))
    try:
        for name, data in files.items():
            path = stage / skill_files.safe_relative(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            path.chmod(0o755 if path.suffix in (".sh", ".py") else 0o644)
        (stage / STAMP).write_text(fingerprint, encoding="utf-8")
        stage.chmod(0o755)
        retired = target.with_name(f".{target.name}.retired-{os.getpid()}")
        if target.exists() or target.is_symlink():
            os.replace(target, retired)
        os.replace(stage, target)
        skill_files.remove_entry(retired)
    finally:
        if stage.exists():
            skill_files.remove_entry(stage)


def _bring_in_line(root: Path, wanted: dict[str, sources.Source]) -> bool:
    """True when every wanted skill is in place (a failed one is retried next time)."""
    complete = True
    root.mkdir(parents=True, exist_ok=True)
    for skill_id, source in wanted.items():
        target = root / skill_id
        if target.is_dir() and not target.is_symlink() and _stamp(target) == source.fingerprint:
            continue
        try:
            files, fingerprint = _fetch(skill_id, source)
            _write(target, files, fingerprint)
        except Exception as exc:  # noqa: BLE001 - one skill must not hide the rest
            complete = False
            logger.warning("skill_local_sync_failed skill_id=%s: %s", skill_id, exc)
    for entry in root.iterdir():
        if entry.name.startswith(".") or entry.is_symlink():
            continue
        if entry.is_dir() and entry.name not in wanted:
            skill_files.remove_entry(entry)
    return complete


def _wanted(owner: Optional[str], all_sources: dict[str, list[sources.Source]]) -> dict[str, sources.Source]:
    return {
        sid: source
        for sid, items in all_sources.items()
        for source in items
        if (source.owner or None) == (owner or None)
    }


# {user id: (capability revision, view)} of the last complete sync in this process.
_synced: dict[Optional[str], tuple] = {}


def materialize_local(user_id: Optional[str] = None) -> Optional[Path]:
    """Bring the shared folder and this user's folder in line; return their view.

    Every skill write moves the capability revision, so a user synced completely
    at the current revision is returned without touching the disk.
    """
    revision = capability_revision.current_revision()
    last = _synced.get(user_id)
    if revision is not None and last is not None and last[0] == revision and (
            last[1] is None or last[1].exists()):
        return last[1]
    with publication_lock():
        everything = sources.desired_cached(None)
        complete = _bring_in_line(get_sandbox_skills_dir(), _wanted(None, everything))
        private = get_user_skills_dir(user_id)
        if private is not None:
            complete = _bring_in_line(private, _wanted(user_id, everything)) and complete
        view = sync_user_skill_view(user_id)
    if complete and revision is not None:
        if len(_synced) > 4096:
            _synced.clear()
        _synced[user_id] = (revision, view)
    return view


def materialize_skill(skill_id: str) -> Optional[str]:
    """One skill's local folder (its owner's for a private skill), or None."""
    skill_files.safe_skill_id(skill_id)
    wanted = sources.desired_cached([skill_id]).get(skill_id, [])
    if not wanted:
        return None
    source = next((s for s in wanted if s.owner), wanted[0])
    root = get_user_skills_dir(source.owner) if source.owner else get_sandbox_skills_dir()
    if root is None:
        return None
    target = root / skill_id
    with publication_lock():
        if not (target.is_dir() and _stamp(target) == source.fingerprint):
            files, fingerprint = _fetch(skill_id, source)
            _write(target, files, fingerprint)
    return str(target)


def purge_skill(skill_id: str) -> bool:
    """Drop the local copies of a deleted skill; shipped skills and unsafe ids are left alone."""
    skill_id = (skill_id or "").strip()
    try:
        skill_files.safe_skill_id(skill_id)
    except ValueError:
        return False
    if (sources.builtin_root() / skill_id).is_dir():
        return False
    if run_capabilities.has_run_capabilities():
        removed = local_publication().remove_local_skill(skill_id)
        local_publication().rebuild_views(None)
        return removed

    with publication_lock():
        removed = False
        roots = [get_sandbox_skills_dir()] + [
            d for d in get_user_skills_root().iterdir() if d.is_dir() and not d.is_symlink()
        ]
        for root in roots:
            target = root / skill_id
            if target.exists() or target.is_symlink():
                skill_files.remove_entry(target)
                removed = True
        return removed
