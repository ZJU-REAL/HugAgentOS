"""Publish skills to object storage when written and reconcile markers."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from contextlib import contextmanager
from typing import Iterable

from core.capabilities.constants import SKILL_MD_NAME
from core.capabilities.skills.store import files as skill_files
from core.capabilities.skills.store import layout, sources
from core.foundation.config import local_mode
from core.foundation.db import engine
from core.foundation.harness.registry import run_capabilities
from core.workspace.files import storage as object_storage
from core.workspace.files.spaces.tree import tree_entries
from core.workspace.files.storage.parallel import each
from sqlalchemy import text

logger = logging.getLogger(__name__)

_LOCAL_LOCKS: dict[str, threading.Lock] = {}
_LOCAL_GUARD = threading.Lock()
_RECONCILE_KEY = "skill-store:reconcile"


def enabled() -> bool:
    return not run_capabilities.has_run_capabilities() and not os.getenv("HUGAGENT_CAPS_ROOT", "").strip()


def uses_published_skills() -> bool:
    return enabled() and not local_mode.local_mode_enabled()


def _advisory_key(name: str) -> int:
    return int.from_bytes(hashlib.sha256(name.encode("utf-8")).digest()[:8], "big", signed=True)


@contextmanager
def _locked(name: str, *, wait: bool = True):
    db = engine.SessionLocal()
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
    """What was published for a skill. ``strict`` tells a missing marker (empty) from an
    unreadable one (raises); otherwise both are empty and one request answers."""
    storage = storage or object_storage.get_storage()
    key = layout.marker_key(skill_id)
    try:
        if strict and not storage.exists(key):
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
    try:
        entries = tree_entries(storage, prefix, limit=1_000_000)
    except Exception:  # noqa: BLE001
        return {}
    return {item.key[len(prefix):]: None for item in entries if not item.is_directory}


def _write_tree(storage, prefix: str, files: dict[str, bytes], old: dict[str, str]) -> dict[str, str]:
    manifest = {name: skill_files.digest(data) for name, data in files.items()}
    old_dirs, new_dirs = set(skill_files.directories(old)), skill_files.directories(files)
    if not old:
        storage.make_directory(prefix)
    for directory in new_dirs:
        if directory not in old_dirs:
            storage.make_directory(prefix + directory + "/")
    changed = [name for name in files if old.get(name) != manifest[name]]
    each(lambda name: storage.upload_bytes(files[name], prefix + name),
         (name for name in changed if name != SKILL_MD_NAME))
    if SKILL_MD_NAME in changed:  # last: it names the files uploaded before it
        storage.upload_bytes(files[SKILL_MD_NAME], prefix + SKILL_MD_NAME)
    each(lambda name: storage.delete(prefix + name), (name for name in old if name not in files))
    new_dir_set = set(new_dirs)
    for directory in reversed(skill_files.directories(old)):
        if directory not in new_dir_set:
            _remove_dir(storage, prefix + directory + "/")
    return manifest


def _remove_dir(storage, prefix: str) -> None:
    try:
        storage.remove_directory(prefix)
    except Exception as exc:  # noqa: BLE001
        logger.debug("skill_store_rmdir_skipped prefix=%s: %s", prefix, exc)


def _delete_tree(storage, prefix: str, manifest: dict[str, str]) -> None:
    each(lambda name: storage.delete(prefix + name), manifest)
    for directory in reversed(skill_files.directories(manifest)):
        _remove_dir(storage, prefix + directory + "/")
    _remove_dir(storage, prefix)


def _sync_one(storage, skill_id: str) -> bool:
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
            continue
        except ValueError as exc:
            logger.warning("skill_store_publish_invalid skill_id=%s: %s", skill_id, exc)
            continue
        scope, prefix = layout.scope(owner), layout.skill_prefix(skill_id, owner)
        previous = (old.get(scope) or {}).get("files")
        if previous is None:
            previous = _listing(storage, prefix)
        new[scope] = {"fingerprint": fingerprint, "files": _write_tree(storage, prefix, files, previous)}
    for scope, location in old.items():
        if scope not in new:
            _delete_tree(storage, layout.skill_prefix(skill_id, layout.owner_of(scope)), location.get("files") or {})
    if new == old:
        return False
    if new:
        storage.upload_bytes(json.dumps({"locations": new}, sort_keys=True).encode("utf-8"), layout.marker_key(skill_id))
    else:
        storage.delete(layout.marker_key(skill_id))
    return True


def sync(skill_ids: Iterable[str]) -> int:
    ids = sorted({sid for sid in skill_ids if sid})
    if not ids or not enabled():
        return 0
    storage, changed = object_storage.get_storage(), 0
    for skill_id in ids:
        try:
            skill_files.safe_skill_id(skill_id)
            with _locked("skill-store:" + skill_id):
                changed += _sync_one(storage, skill_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("skill_store_publish_failed skill_id=%s: %s", skill_id, exc)
    if changed:
        logger.info("skill_store_published changed=%d of %d", changed, len(ids))
    return changed


def published_ids(storage=None) -> set[str]:
    storage, found, cursor = storage or object_storage.get_storage(), set(), None
    while True:
        try:
            page = storage.list_directory(layout.markers_prefix(), cursor=cursor, limit=1000)
        except Exception:  # noqa: BLE001
            return found
        for entry in page.entries:
            if not entry.is_directory and entry.name.endswith(".json"):
                found.add(entry.name[:-5])
        if not page.next_cursor:
            return found
        cursor = page.next_cursor


def _in_line(marker: dict, wanted: list) -> bool:
    locations = marker.get("locations") or {}
    fingerprints = {layout.scope(s.owner): s.fingerprint for s in wanted}
    return bool(locations) and locations.keys() == fingerprints.keys() and all(
        (locations[scope] or {}).get("fingerprint") == fp for scope, fp in fingerprints.items()
    )


def reconcile(*, wait: bool = False) -> int:
    if not enabled():
        return 0
    with _locked(_RECONCILE_KEY, wait=wait) as got:
        if not got:
            return 0
        storage = object_storage.get_storage()
        wanted, published = sources.desired(None), published_ids(storage)

        def stale(skill_id: str) -> bool:
            return skill_id not in published or not _in_line(read_marker(skill_id, storage), wanted.get(skill_id, []))

        ids = sorted(set(wanted) | published)
        return sync(sid for sid, bad in zip(ids, each(stale, ids)) if bad)
