"""Per-user cache of sealed desktop manifests, shared by builders and routes.

Desktop clients revalidate manifests with ``If-None-Match`` in the background.
An entry answers that revalidation from its stored revision alone: no rebuild,
copy, content scan or hash. Entries expire after the same 30 s as the effective
capability resolution, and earlier when the cross-worker capability revision
(bumped by any admin MCP server or skill write) moves, so another worker's
change is not hidden behind this worker's cache.
"""

from __future__ import annotations

import copy
import time
from typing import Any, Dict, Optional, Tuple

from features.desktop.capability.configs import _effective_lock, _ttl_put
from features.desktop.constants import EFFECTIVE_CONFIG_TTL_S

# (kind, user_id) -> (built_at, capability revision, manifest)
_entries: Dict[Tuple[str, str], Tuple[float, Optional[str], Dict[str, Any]]] = {}


def capability_stamp() -> Optional[str]:
    """The shared capability revision (None when it cannot be read)."""
    from core.db.capability_revision import current_revision

    return current_revision()


def _fresh(kind: str, user_id: str, stamp: Optional[str]) -> Optional[Dict[str, Any]]:
    """Live entry without copying; callers must not mutate it. Lock held by caller."""
    hit = _entries.get((kind, str(user_id)))
    if hit is None or time.monotonic() - hit[0] >= EFFECTIVE_CONFIG_TTL_S or hit[1] != stamp:
        return None
    return hit[2]


def get(kind: str, user_id: str) -> Optional[Dict[str, Any]]:
    stamp = capability_stamp()  # may read the database: never under the shared lock
    with _effective_lock:
        hit = _fresh(kind, user_id, stamp)
        return None if hit is None else copy.deepcopy(hit)


def revision(kind: str, user_id: str) -> Optional[str]:
    """The cached manifest's revision, or None when there is no fresh entry."""
    stamp = capability_stamp()
    with _effective_lock:
        hit = _fresh(kind, user_id, stamp)
        return None if hit is None else str(hit.get("revision") or "") or None


def put(kind: str, user_id: str, manifest: Dict[str, Any], *, stamp: Optional[str], built_at: float) -> None:
    """Store a manifest built from data read at ``built_at`` under ``stamp``."""
    with _effective_lock:
        _ttl_put(_entries, (kind, str(user_id)), (built_at, stamp, copy.deepcopy(manifest)), time.monotonic())


def clear() -> None:
    with _effective_lock:
        _entries.clear()
