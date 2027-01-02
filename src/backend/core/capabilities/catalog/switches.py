"""The administrator's catalog switches: read which items are on, turn them on or off, reorder."""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from core.capabilities.catalog.items import bucket_item_kind, catalog_item, normalize_kind
from core.capabilities.catalog.loader import load_catalog, shared_catalog, write_catalog
from core.capabilities.constants import CATALOG_BUCKETS


def is_enabled(kind: str, item_id: str) -> bool:
    items = shared_catalog(include_runtime_details=False).get(normalize_kind(kind), ())
    return next((item["enabled"] for item in items if item["id"] == item_id), False)


def get_enabled_ids(kind: str) -> List[str]:
    """Ids switched on in one bucket; empty for a kind the catalog does not have."""
    items = shared_catalog(include_runtime_details=False).get(normalize_kind(kind), ())
    return [item["id"] for item in items if item["enabled"]]


def _editable(kind: str) -> Tuple[str, Dict[str, Any]]:
    """The bucket name and a catalog copy for an administrator's change."""
    kind = normalize_kind(kind)
    if kind not in CATALOG_BUCKETS:
        raise ValueError(f"unsupported kind: {kind}")
    return kind, load_catalog(include_runtime_details=False)


def set_enabled(kind: str, item_id: str, enabled: bool) -> Dict[str, Any]:
    kind, catalog = _editable(kind)
    target = next((item for item in catalog[kind] if item["id"] == item_id), None)
    if target is None:
        target = catalog_item(
            item_id=item_id,
            kind=bucket_item_kind(kind),
            name=item_id,
            description=f"Catalog item: {item_id}",
            enabled=enabled,
        )
        catalog[kind].append(target)
    else:
        target["enabled"] = bool(enabled)
    write_catalog(catalog, kind=kind, item_id=item_id)
    return {"item": target, "catalog": catalog}


def reorder_items(kind: str, ordered_ids: List[str]) -> Dict[str, Any]:
    kind, catalog = _editable(kind)
    remaining = {item["id"]: item for item in catalog[kind]}
    asked = [remaining.pop(item_id) for item_id in map(str, ordered_ids) if item_id in remaining]
    catalog[kind] = asked + list(remaining.values())
    write_catalog(catalog, kind=kind)
    return {"catalog": catalog}
