"""Read-only, account-scoped desktop update detection.

A global cache epoch is not evidence of a change in this account. Compare the
actual manifests with the accepted local snapshots; never reconcile or download.

A check is meant to be cheap enough to run in the background:

- each kind is revalidated with ``If-None-Match`` (no ``Cache-Control: no-cache``),
  so an unchanged account costs the cloud a cached-revision compare and a 304;
- the four manifests are fetched in parallel, and no lock is held across IO;
- when every revision matches, nothing is copied or hashed. Only a kind whose
  revision differs has its entries compared by content, because a revision also
  covers enable toggles and order, which are not updates for this device.
"""

from __future__ import annotations
from features.desktop.bridge import client as bridge_client
from features.desktop.bridge import client_state as bridge_client_state
from features.desktop.bridge import identity as bridge_identity

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Optional, Tuple

from features.desktop.bridge import cloud_http
from features.desktop.bridge import bundles as bundles
from features.desktop.bridge import skills as skills
from core.capabilities.manifest_protocol import canonical_hash, validate_manifest, validate_skill_manifest, validate_entity_manifest

KINDS = ("mcp", "skill", "agent", "plugin")
_PATHS = {
    "mcp": "manifest",
    "skill": "skills/manifest",
    "agent": "agents/manifest",
    "plugin": "plugins/manifest",
}

# Guards only the in-memory caches below; never held across network IO.
_lock = threading.Lock()
_cache_key: Tuple[Any, ...] = ()
_cache_until = 0.0
_cache_result: dict[str, Any] = {"changed": None}
# kind -> (local revision, cloud revision) whose entries were found equal in
# content (they differ only by toggles/order). Revalidating against that cloud
# revision keeps a toggle-only difference on the 304 path as well.
_equivalent: Dict[str, Tuple[str, str]] = {}
CHECK_INTERVAL_SECONDS = 60.0


def _mcp_revision() -> Optional[str]:
    with bridge_client_state.manifest_lock:
        manifest = bridge_client_state.manifest
        return None if manifest is None else str(manifest.get("revision") or "")


def _revisions() -> Dict[str, Optional[str]]:
    """Accepted local revisions, read without copying any manifest."""
    return {"mcp": _mcp_revision(), "skill": skills.synced_revision(), **bundles.synced_revisions()}


def _snapshot(kind: str) -> Optional[Dict[str, Any]]:
    if kind == "mcp":
        return bridge_client.synced_manifest()
    if kind == "skill":
        return skills.synced_manifest()
    return bundles.synced_manifests().get(kind)


def _content(manifest):
    # Initial cloud toggles do not override this device's choices. Only remove
    # top-level entry flags: tool schemas and nested definitions remain exact.
    entries = manifest.get("servers", manifest.get("skills", manifest.get("entries", [])))
    return sorted(
        canonical_hash({k: v for k, v in entry.items() if k not in ("enabled", "is_enabled")})
        for entry in entries
    )


def _fetch(st, kind, etag_revision) -> Optional[Dict[str, Any]]:
    """The cloud manifest, or None when the cloud confirms ``etag_revision`` (304)."""
    response = cloud_http.get(
        f"{st['cloud_base']}/api/v1/desktop/capability/{_PATHS[kind]}",
        headers={**bridge_identity.cloud_headers(st), "If-None-Match": f'"{etag_revision}"'},
        timeout=10.0,
    )
    bridge_identity.require_current_account(st)
    if response.status_code == 304:
        return None
    response.raise_for_status()
    raw = response.json().get("data")
    if kind == "mcp":
        return validate_manifest(raw)
    if kind == "skill":
        return validate_skill_manifest(raw)
    return validate_entity_manifest(raw, kind)


def _kind_changed(st, kind: str, local_revision: str, etag_revision: str) -> bool:
    remote = _fetch(st, kind, etag_revision)
    if remote is None or remote["revision"] == local_revision:
        return False
    local = _snapshot(kind)
    if local is None or local.get("revision") != local_revision:
        # The accepted snapshot moved while we were fetching; the caller
        # notices and reports unknown rather than comparing against it.
        return False
    if _content(remote) != _content(local):
        return True
    with _lock:
        _equivalent[kind] = (local_revision, remote["revision"])
    return False


def check(st: dict[str, Any]) -> dict[str, Any]:
    """Return changed=None when comparison is unavailable, never a false update."""
    global _cache_key, _cache_until, _cache_result
    with bridge_identity.account_scope(st):
        local = _revisions()
    if any(revision is None for revision in local.values()):
        return {"changed": None}
    key = (bridge_identity.state_fingerprint(st), tuple(local[kind] for kind in KINDS))
    with _lock:
        if key == _cache_key and time.monotonic() < _cache_until:
            return dict(_cache_result)
        etags = {}
        for kind in KINDS:
            pair = _equivalent.get(kind)
            etags[kind] = pair[1] if pair and pair[0] == local[kind] else local[kind]
    try:
        with ThreadPoolExecutor(max_workers=len(KINDS), thread_name_prefix="cap-sync-check") as pool:
            futures = [pool.submit(_kind_changed, st, kind, local[kind], etags[kind]) for kind in KINDS]
            changed = any([future.result() for future in futures])
        # Automatic recovery or another window may have synchronized while
        # the comparison was in flight. Do not publish against an old base.
        with bridge_identity.account_scope(st):
            if local != _revisions():
                return {"changed": None}
            result = {"changed": changed}
    except Exception:
        # Network/protocol failures are unknown, not an update. No credentials
        # or raw upstream error bodies are exposed by this advisory endpoint.
        bridge_identity.require_current_account(st)
        result = {"changed": None}
    with _lock:
        _cache_key, _cache_result = key, result
        _cache_until = time.monotonic() + CHECK_INTERVAL_SECONDS
    return dict(result)
