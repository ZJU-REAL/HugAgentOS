"""Process caches for prompt versions."""
from __future__ import annotations
import copy
from dataclasses import dataclass, field
from threading import Lock
from typing import Any, Callable, Dict, Optional

from core.db.capability_revision import RevisionMemo


@dataclass
class PromptVersionsState:
    fs_parts_cache: Dict[str, tuple] = field(default_factory=lambda: {})
    fs_parts_cache_lock: object = field(default_factory=lambda: Lock())
    # kind -> active version (None: no active version / unknown kind), valid for
    # one capability revision. Prompt writes move that revision in their own
    # transaction, so every worker drops these entries on its next lookup.
    active_versions: RevisionMemo[Optional[Dict[str, Any]]] = field(default_factory=RevisionMemo)


_STATE = PromptVersionsState()


def process_state() -> PromptVersionsState:
    return _STATE


def cached_active_version(
    kind: str, revision: Optional[str], load: Callable[[str], Optional[Dict[str, Any]]]
) -> Optional[Dict[str, Any]]:
    """``load(kind)`` once per capability revision; the caller owns the returned copy.

    ``revision`` None means the revision could not be read: nothing is cached. A
    write moves the revision (in this worker as soon as it commits), so a value
    loaded just before a write is only ever served under the old revision.
    Callers may change what they get, so the shared entry is copied out.
    """
    value = _STATE.active_versions.get(revision, kind, lambda: load(kind))
    return value if revision is None else copy.deepcopy(value)
