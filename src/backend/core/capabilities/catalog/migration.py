"""Catalog shape migration and item coercion helpers.

Handles legacy catalog.json formats and normalises items into the
canonical schema expected by the frontend.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from core.capabilities.catalog.common import _item

_LOGGER = logging.getLogger(__name__)


def _ensure_array_node(data: Dict[str, Any], key: str) -> None:
    node = data.get(key)
    if not isinstance(node, list):
        data[key] = []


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
    item_kind = str(item.get("kind", "")).strip()
    if not item_kind:
        if kind_bucket == "agents":
            item_kind = "subagent"
        elif kind_bucket == "mcp":
            item_kind = "mcp_server"
        elif kind_bucket == "kb":
            item_kind = "knowledge_base"
        else:
            item_kind = "tool_bundle"
    return _item(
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


_BUCKETS = ("skills", "agents", "mcp", "kb")


def normalize(raw: Dict[str, Any]) -> Dict[str, Any]:
    """The four-bucket catalog with every item in the canonical schema.

    Pure: the file is never rewritten here. A file without all four buckets
    (including the pre-bucket ``{router_strategy, subagent, mcp_server}``
    shape) is read as the defaults plus whatever it had switched; the next
    administrator write persists the current shape. The loader caches the
    result until the file changes, so this runs once per file version.
    """
    if not all(k in raw for k in _BUCKETS):
        return _migrate_legacy_shape(raw)
    out = dict(raw)
    for key in _BUCKETS:
        _ensure_array_node(out, key)
        normalized: List[Dict[str, Any]] = []
        for x in out.get(key, []):
            if isinstance(x, dict):
                item = _coerce_item(x, key)
                if item:
                    normalized.append(item)
        out[key] = normalized
    return out


def _migrate_legacy_shape(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Rebuild a legacy-shaped catalog on top of the repository defaults.

    {
      "router_strategy": {...},
      "subagent": {...},
      "mcp_server": {...}
    }
    """
    from core.capabilities.catalog.loader import _default_catalog

    out = _default_catalog()

    subagent = raw.get("subagent")
    if isinstance(subagent, dict):
        migrated_agents: List[Dict[str, Any]] = []
        for sid, sval in subagent.items():
            enabled = bool(sval.get("enabled")) if isinstance(sval, dict) else False
            migrated_agents.append(
                _item(
                    item_id=str(sid),
                    kind="subagent",
                    name=str(sid),
                    description=f"Legacy migrated subagent: {sid}",
                    enabled=enabled,
                )
            )
        if migrated_agents:
            out["agents"] = migrated_agents

    mcp = raw.get("mcp_server")
    if isinstance(mcp, dict):
        migrated_mcp: List[Dict[str, Any]] = []
        for mid, mval in mcp.items():
            enabled = bool(mval.get("enabled")) if isinstance(mval, dict) else False
            migrated_mcp.append(
                _item(
                    item_id=str(mid),
                    kind="mcp_server",
                    name=str(mid),
                    description=f"Legacy migrated mcp server: {mid}",
                    enabled=enabled,
                    config={"server": str(mid)},
                )
            )
        if migrated_mcp:
            out["mcp"] = migrated_mcp

    # Router strategy is intentionally no longer exposed in catalog.
    # Keep a migration trace in logs so legacy behavior changes are auditable.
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
