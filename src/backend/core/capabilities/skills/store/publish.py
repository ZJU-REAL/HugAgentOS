"""Publish skills to object storage when they are written; nothing reads them back to decide.

``sync(ids)`` brings each skill's published copies in line with its sources:
changed files first and ``SKILL.md`` last, then removals, then the marker that
records the fingerprint and per-file digests. An unchanged fingerprint costs one
marker read; a changed one rewrites only files whose digest changed. ``reconcile``
compares every skill's marker with its sources and syncs those that differ, to
repair anything a crash left behind.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
from contextlib import contextmanager
from typing import Iterable, Optional

from core.capabilities.skills.store import layout, sources
from core.capabilities.skills.store import files as skill_files
from core.capabilities.constants import SKILL_MD_NAME

logger = logging.getLogger(__name__)

_LOCAL_LOCKS: dict[str, threading.Lock] = {}
_LOCAL_GUARD = threading.Lock()
_RECONCILE_KEY = "skill-store:reconcile"


def enabled() -> bool:
    """Server deployments publish; the desktop app keeps its own capability store.

    A desktop helper process (an MCP server) may not register the capability
    provider, so the desktop is also recognised by its capability root.
    """
    import os

    from core.harness.registry.run_capabilities import has_run_capabilities

    return not has_run_capabilities() and not os.getenv("HUGAGENT_CAPS_ROOT", "").strip()


def uses_published_skills() -> bool:
    """Whether runs read skills from their published copies (server, not local mode)."""
    from core.config.local_mode import local_mode_enabled

    return enabled() and not local_mode_enabled()


def _storage():
    from core.files.storage import get_storage

    return get_storage()


def _advisory_key(name: str) -> int:
    return int.from_bytes(hashlib.sha256(name.encode("utf-8")).digest()[:8], "big", signed=True)


@contextmanager
def _locked(name: str, *, wait: bool = True):
    """Serialize work on ``name`` across processes (PostgreSQL) or threads (others).

    Yields False when ``wait`` is off and someone else holds it."""
    from sqlalchemy import text

    from core.db.engine import SessionLocal

    db = SessionLocal()
    try:
        if db.get_bind().dialect.name == "postgresql":
            key = {"k": _advisory_key(name)}
            if wait:
                db.execute(text("SELECT pg_advisory_lock(:k)"), key)
                got = True
            else:
                got = bool(db.execute(text("SELECT pg_try_advisory_lock(:k)"), key).scalar())
            try:
                yield got
            finally:
                if got:
                    db.execute(text("SELECT pg_advisory_unlock(:k)"), key)
                db.commit()
        else:
            with _LOCAL_GUARD:
                lock = _LOCAL_LOCKS.setdefault(name, threading.Lock())
            got = lock.acquire(blocking=wait)
            try:
                yield got
            finally:
                if got:
                    lock.release()
    finally:
        db.close()


def read_marker(skill_id: str, storage=None, *, strict: bool = False) -> dict:
    """The skill's marker, or ``{}`` when nothing is published.

    ``strict`` raises on a storage error instead of answering "nothing published":
    a publisher that took a failed read for absence would forget old copies.
    """
    storage = storage or _storage()
    key = layout.marker_key(skill_id)
    try:
        if not storage.exists(key):
            return {}
        raw = storage.download_bytes(key)
    except Exception:  # noqa: BLE001
        if strict:
            raise
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _listing(storage, prefix: str) -> dict[str, None]:
    """Every file under ``prefix`` (no digests): what a publish left without a marker."""
    from core.files.spaces.tree import tree_entries

    try:
        entries = tree_entries(storage, prefix, limit=1_000_000)
    except Exception:  # noqa: BLE001 - nothing there
        return {}
    return {item.key[len(prefix):]: None for item in entries if not item.is_directory}


def _write_tree(storage, prefix: str, files: dict[str, bytes], old: dict[str, str]) -> dict[str, str]:
    manifest = {name: skill_files.digest(data) for name, data in files.items()}
    old_dirs = set(skill_files.directories(old))
    if not old:
        storage.make_directory(prefix)
    for directory in skill_files.directories(files):
        if directory not in old_dirs:
            storage.make_directory(prefix + directory + "/")
    for name in sorted(n for n in files if n != SKILL_MD_NAME) + [SKILL_MD_NAME]:
        if old.get(name) != manifest[name]:
            storage.upload_bytes(files[name], prefix + name)
    for name in old:
        if name not in files:
            storage.delete(prefix + name)
    for directory in reversed(skill_files.directories(old)):
        if directory not in skill_files.directories(files):
            _remove_dir(storage, prefix + directory + "/")
    return manifest


def _remove_dir(storage, prefix: str) -> None:
    try:
        storage.remove_directory(prefix)
    except Exception as exc:  # noqa: BLE001 - a leftover empty directory is harmless
        logger.debug("skill_store_rmdir_skipped prefix=%s: %s", prefix, exc)


def _delete_tree(storage, prefix: str, manifest: dict[str, str]) -> None:
    for name in manifest:
        storage.delete(prefix + name)
    for directory in reversed(skill_files.directories(manifest)):
        _remove_dir(storage, prefix + directory + "/")
    _remove_dir(storage, prefix)


def _sync_one(storage, skill_id: str) -> bool:
    """Bring one skill's published copies in line with its sources; True if anything changed.

    Runs under the skill's lock and reads its sources there, so a job queued
    earlier can never delete a copy another process has published since.
    """
    old = read_marker(skill_id, storage, strict=True).get("locations") or {}
    new: dict[str, dict] = {}
    for source in sources.desired([skill_id]).get(skill_id, []):
        current = old.get(layout.scope(source.owner))
        if current and current.get("fingerprint") == source.fingerprint:
            new[layout.scope(source.owner)] = current
            continue
        try:
            files, fingerprint, owner = source.load()
        except FileNotFoundError:
            continue  # deleted or no longer ready since it was listed
        except ValueError as exc:
            # An unsafe package (bad paths) is not served at all, old copy included.
            logger.warning("skill_store_publish_invalid skill_id=%s: %s", skill_id, exc)
            continue
        scope = layout.scope(owner)
        prefix = layout.skill_prefix(skill_id, owner)
        previous = (old.get(scope) or {}).get("files")
        if previous is None:
            # No marker for this copy: clear whatever an interrupted publish left.
            previous = _listing(storage, prefix)
        manifest = _write_tree(storage, prefix, files, previous)
        new[scope] = {"fingerprint": fingerprint, "files": manifest}
    for scope, location in old.items():
        if scope not in new:
            _delete_tree(storage, layout.skill_prefix(skill_id, layout.owner_of(scope)),
                         location.get("files") or {})
    if new == old:
        return False
    if new:
        storage.upload_bytes(json.dumps({"locations": new}, sort_keys=True).encode("utf-8"),
                             layout.marker_key(skill_id))
    else:
        storage.delete(layout.marker_key(skill_id))
    return True


def sync(skill_ids: Iterable[str]) -> int:
    """Publish the current state of ``skill_ids``; returns how many changed."""
    ids = sorted({sid for sid in skill_ids if sid})
    if not ids or not enabled():
        return 0
    storage = _storage()
    changed = 0
    for skill_id in ids:
        try:
            skill_files.safe_skill_id(skill_id)
            with _locked("skill-store:" + skill_id):
                changed += _sync_one(storage, skill_id)
        except Exception as exc:  # noqa: BLE001 - one skill must not block the others
            logger.warning("skill_store_publish_failed skill_id=%s: %s", skill_id, exc)
    if changed:
        logger.info("skill_store_published changed=%d of %d", changed, len(ids))
    return changed


def published_ids(storage=None) -> set[str]:
    storage = storage or _storage()
    found: set[str] = set()
    cursor: Optional[str] = None
    while True:
        try:
            page = storage.list_directory(layout.markers_prefix(), cursor=cursor, limit=1000)
        except Exception:  # noqa: BLE001 - nothing published yet
            return found
        for entry in page.entries:
            if not entry.is_directory and entry.name.endswith(".json"):
                found.add(entry.name[: -len(".json")])
        if not page.next_cursor:
            return found
        cursor = page.next_cursor


def _in_line(marker: dict, wanted: list) -> bool:
    """Whether a marker already records exactly these sources' fingerprints."""
    locations = marker.get("locations") or {}
    fingerprints = {layout.scope(s.owner): s.fingerprint for s in wanted}
    return bool(locations) and locations.keys() == fingerprints.keys() and all(
        (locations[scope] or {}).get("fingerprint") == fp for scope, fp in fingerprints.items())


def reconcile(*, wait: bool = False) -> int:
    """Repair every skill's published copy; one process at a time runs it.

    Markers are read in parallel and only skills whose marker differs from their
    sources are synced (under their locks), so a repair with nothing to do costs
    one marker read per skill. The periodic repair skips when another process is
    already running one; ``wait`` (after a bulk statement) queues behind it instead.
    """
    from concurrent.futures import ThreadPoolExecutor

    if not enabled():
        return 0
    with _locked(_RECONCILE_KEY, wait=wait) as got:
        if not got:
            return 0
        storage = _storage()
        wanted = sources.desired(None)
        published = published_ids(storage)

        def stale(skill_id: str) -> bool:
            if skill_id not in published:
                return True
            return not _in_line(read_marker(skill_id, storage), wanted.get(skill_id, []))

        ids = sorted(set(wanted) | published)
        with ThreadPoolExecutor(max_workers=8, thread_name_prefix="skill-marker") as pool:
            out_of_line = [sid for sid, bad in zip(ids, pool.map(stale, ids)) if bad]
        return sync(out_of_line)
