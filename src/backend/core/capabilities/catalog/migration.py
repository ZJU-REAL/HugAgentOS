"""Read legacy catalog.json shapes into the canonical item schema."""

from __future__ import annotations

import logging
from typing import Any, Dict

from core.capabilities.catalog.items import bucket_item_kind, catalog_item
from core.capabilities.constants import CATALOG_BUCKETS

_LOGGER = logging.getLogger(__name__)


def _coerce_item(item: Dict[str, Any], kind_bucket: str) -> Dict[str, Any]:
    item_id = str(item.get("id", "")).strip()
    if not item_id:
        return {}
    name = str(item.get("name", item_id)).strip() or item_id
    description = str(item.get("description", item.get("desc", name))).strip() or name
    version = str(item.get("version", "v1")).strip() or "v1"
    config = item.get("config")
    detail = item.get("detail")
    icon = item.get("icon")
    item_kind = str(item.get("kind", "")).strip() or bucket_item_kind(kind_bucket)
    return catalog_item(
        item_id=item_id,
        kind=item_kind,
        name=name,
        description=description,
        enabled=bool(item.get("enabled")),
        version=version,
        config=config if isinstance(config, dict) else None,
        detail=detail if isinstance(detail, str) else None,
        icon=icon if isinstance(icon, str) and icon else None,
    )


def normalize(raw: Dict[str, Any], defaults: Dict[str, Any]) -> Dict[str, Any]:
    """The four-bucket catalog with every item in the canonical schema.

    Pure: the file is never rewritten here. A file without all four buckets
    (including the pre-bucket ``{router_strategy, subagent, mcp_server}``
    shape) is read as the defaults plus whatever it had switched; the next
    administrator write persists the current shape. The loader caches the
    result until the file changes, so this runs once per file version.
    """
    if not all(k in raw for k in CATALOG_BUCKETS):
        return _migrate_legacy_shape(raw, defaults)
    out = dict(raw)
    for key in CATALOG_BUCKETS:
        node = raw[key] if isinstance(raw[key], list) else []
        items = (_coerce_item(x, key) for x in node if isinstance(x, dict))
        out[key] = [item for item in items if item]
    return out


def _legacy_enabled(node: Any) -> Dict[str, bool]:
    """``{item id: switched on}`` of a legacy ``{id: {"enabled": ...}}`` bucket."""
    if not isinstance(node, dict):
        return {}
    return {
        str(key): bool(value.get("enabled")) if isinstance(value, dict) else False
        for key, value in node.items()
    }


def _migrate_legacy_shape(raw: Dict[str, Any], defaults: Dict[str, Any]) -> Dict[str, Any]:
    """Rebuild a legacy-shaped catalog on top of the repository defaults.

    {
      "router_strategy": {...},
      "subagent": {...},
      "mcp_server": {...}
    }
    """
    out = dict(defaults)
    if agents := _legacy_enabled(raw.get("subagent")):
        out["agents"] = [
            catalog_item(
                item_id=sid, kind="subagent", name=sid,
                description=f"Legacy migrated subagent: {sid}", enabled=enabled,
            )
            for sid, enabled in agents.items()
        ]
    if servers := _legacy_enabled(raw.get("mcp_server")):
        out["mcp"] = [
            catalog_item(
                item_id=mid, kind="mcp_server", name=mid,
                description=f"Legacy migrated mcp server: {mid}", enabled=enabled,
                config={"server": mid},
            )
            for mid, enabled in servers.items()
        ]

    # No longer part of the catalog; the log keeps the changed behavior auditable.
    router = raw.get("router_strategy")
    if isinstance(router, dict):
        enabled = bool(router.get("enabled"))
        strategy = str(router.get("value", "")).strip() or str(router.get("strategy", "")).strip() or "unknown"
        _LOGGER.info(
            "catalog migration ignored legacy router_strategy (strategy=%s, enabled=%s); "
            "chat always routes to the main agent",
            strategy,
            enabled,
        )
    return out
