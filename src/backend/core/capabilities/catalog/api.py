"""Project-local capability catalog public API surface."""

from __future__ import annotations

from typing import Any, Dict, List

from core.capabilities.catalog.common import _item, _normalize_kind
from core.capabilities.catalog.loader import (
    _write_catalog,
    ensure_default_catalog,
    load_catalog,
    shared_catalog,
)

__all__ = [
    "get_catalog", "is_enabled", "get_enabled_ids",
    "set_enabled", "reorder_items", "ensure_default_catalog",
]

_KINDS = {"skills", "agents", "mcp", "kb"}
_ITEM_KIND = {"agents": "subagent", "mcp": "mcp_server", "kb": "knowledge_base"}


def get_catalog(*, include_runtime_details: bool = True, fresh: bool = False) -> Dict[str, Any]:
    """Load catalog.json; if missing or invalid, recreate defaults.

    Results are cached in-memory until the catalog file or the capability
    revision changes; ``fresh`` reads the latest state (and refreshes the
    cache) instead.
    """
    return load_catalog(include_runtime_details=include_runtime_details, fresh=fresh)


def is_enabled(kind: str, item_id: str) -> bool:
    kind = _normalize_kind(kind)
    if kind not in _KINDS:
        return False
    node = shared_catalog(include_runtime_details=False).get(kind)
    return next((bool(i.get("enabled")) for i in (node if isinstance(node, list) else ()) if isinstance(i, dict) and str(i.get("id")) == item_id), False)


def get_enabled_ids(kind: str) -> List[str]:
    node = shared_catalog(include_runtime_details=False).get(_normalize_kind(kind))
    if not isinstance(node, list):
        return []
    return [iid for item in node if isinstance(item, dict) and item.get("enabled") and (iid := str(item.get("id", "")).strip())]


def _default_item_for_kind(kind: str, item_id: str, enabled: bool) -> Dict[str, Any]:
    return _item(
        item_id=item_id, kind=_ITEM_KIND.get(kind, "tool_bundle"),
        name=item_id, description=f"Catalog item: {item_id}", enabled=enabled,
    )


def set_enabled(kind: str, item_id: str, enabled: bool) -> Dict[str, Any]:
    kind = _normalize_kind(kind)
    if kind not in _KINDS:
        raise ValueError(f"unsupported kind: {kind}")
    cat = get_catalog(include_runtime_details=False)
    node = cat.get(kind)
    if not isinstance(node, list):
        node = cat[kind] = []
    target = next((x for x in node if isinstance(x, dict) and str(x.get("id")) == item_id), None)
    if target is None:
        target = _default_item_for_kind(kind, item_id, bool(enabled))
        node.append(target)
    else:
        target["enabled"] = bool(enabled)
    _write_catalog(cat)
    return {"item": target, "catalog": cat}


def reorder_items(kind: str, ordered_ids: List[str]) -> Dict[str, Any]:
    kind = _normalize_kind(kind)
    if kind not in _KINDS:
        raise ValueError(f"unsupported kind: {kind}")
    cat = get_catalog(include_runtime_details=False)
    node = cat.get(kind)
    if not isinstance(node, list):
        return {"catalog": cat}
    by_id = {str(x.get("id")): x for x in node if isinstance(x, dict)}
    new_node, seen = [], set()
    for raw_id in ordered_ids:
        item_id = str(raw_id)
        if item_id in by_id and item_id not in seen:
            new_node.append(by_id[item_id])
            seen.add(item_id)
    new_node.extend(x for x in node if isinstance(x, dict) and str(x.get("id")) not in seen)
    cat[kind] = new_node
    _write_catalog(cat)
    return {"catalog": cat}
