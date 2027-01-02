"""Read one published skill file for the backend (the model's file tool, runtime hints).

A user reads their own private copy of a skill id when one exists, else the
shared copy. Built-in skills are read from the shipped folder they were
published from. When a write has not been published yet, the file comes from
the source itself, so a reader is never served an older state than the database.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Optional

from core.capabilities.skills.store import files as skill_files
from core.capabilities.skills.store import layout, publish, sources
from core.workspace.files import storage as object_storage

_SMALL = 1 << 20  # cache files up to 1 MiB (SKILL.md, _scripts.json, short scripts)
_CACHE_BYTES = 32 << 20  # per process, across all cached files
_cache: "OrderedDict[tuple[str, str], bytes]" = OrderedDict()
_cached_bytes = 0
_guard = threading.Lock()


_locations: dict[tuple[str, str, str], dict] = {}


def published_files(skill_id: str, source: sources.Source) -> Optional[dict]:
    """The published file digests of ``source``, or None while its publication is pending.

    A marker entry with the source's fingerprint describes immutable content, so
    it is cached under that fingerprint.
    """
    key = (skill_id, layout.scope(source.owner), source.fingerprint)
    files = _locations.get(key)
    if files is not None:
        return files
    location = (publish.read_marker(skill_id).get("locations") or {}).get(key[1])
    if not location or location.get("fingerprint") != source.fingerprint:
        return None
    files = dict(location.get("files") or {})
    with _guard:
        if len(_locations) > 4096:
            _locations.clear()
        _locations[key] = files
    return files


def _source(skill_id: str, user_id: Optional[str]) -> Optional[sources.Source]:
    wanted = sources.desired_cached([skill_id]).get(skill_id, [])
    mine = [s for s in wanted if s.owner and s.owner == user_id]
    shared = [s for s in wanted if not s.owner]
    return (mine or shared or [None])[0]


def _read_from_source(source: sources.Source, rel_path: str) -> bytes:
    files, _fingerprint, _owner = source.load()
    if rel_path not in files:
        raise FileNotFoundError(f"{source.skill_id}/{rel_path}")
    return files[rel_path]


def manifest(skill_id: str, user_id: Optional[str] = None) -> Optional[dict[str, str]]:
    """``{relative path: sha256}`` of the copy this user reads, or None."""
    skill_files.safe_skill_id(skill_id)
    source = _source(skill_id, user_id)
    if source is None:
        return None
    published = published_files(skill_id, source)
    if published is not None:
        return dict(published)
    files, _fingerprint, _owner = source.load()
    return {name: skill_files.digest(data) for name, data in files.items()}


def read_file(skill_id: str, rel_path: str, user_id: Optional[str] = None) -> bytes:
    """One file of a skill; raises FileNotFoundError when it has no such file."""
    skill_files.safe_skill_id(skill_id)
    rel_path = skill_files.safe_relative(rel_path)
    source = _source(skill_id, user_id)
    if source is None:
        raise FileNotFoundError(f"{skill_id}/{rel_path}")
    if source.builtin:
        path = sources.builtin_root() / skill_id / rel_path
        if not path.is_file():
            raise FileNotFoundError(f"{skill_id}/{rel_path}")
        return path.read_bytes()
    published = published_files(skill_id, source)
    if published is None:
        return _read_from_source(source, rel_path)
    sha = published.get(rel_path)
    if sha is None:
        raise FileNotFoundError(f"{skill_id}/{rel_path}")
    key = (layout.skill_prefix(skill_id, source.owner) + rel_path, sha)
    with _guard:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    data = object_storage.get_storage().download_bytes(key[0])
    if skill_files.digest(data) != sha:
        # Republished while we read: serve the current row, cache nothing.
        return _read_from_source(source, rel_path)
    if len(data) <= _SMALL:
        global _cached_bytes
        with _guard:
            if key not in _cache:
                _cache[key] = data
                _cached_bytes += len(data)
            while _cached_bytes > _CACHE_BYTES:
                _cached_bytes -= len(_cache.popitem(last=False)[1])
    return data


def read_text(skill_id: str, rel_path: str, user_id: Optional[str] = None) -> str:
    return read_file(skill_id, rel_path, user_id).decode("utf-8")
