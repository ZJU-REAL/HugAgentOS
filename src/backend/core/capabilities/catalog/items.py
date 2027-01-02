"""The shape of one catalog item, and merging lists of them."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

_ITEM_KIND = {"agents": "subagent", "mcp": "mcp_server", "kb": "knowledge_base"}
_KIND_ALIASES = {
    "skill": "skills",
    "agent": "agents",
    "subagent": "agents",
    "subagents": "agents",
    "mcp_server": "mcp",
    "mcp_servers": "mcp",
    "knowledge_base": "kb",
}


def bucket_item_kind(bucket: str) -> str:
    """The item ``kind`` a catalog bucket holds."""
    return _ITEM_KIND.get(bucket, "tool_bundle")


def normalize_kind(kind: str) -> str:
    raw = (kind or "").strip().lower()
    return _KIND_ALIASES.get(raw, raw)


def catalog_item(
    *,
    item_id: str,
    kind: str,
    name: str,
    description: str,
    enabled: bool,
    version: str = "1",
    config: Optional[Dict[str, Any]] = None,
    detail: Optional[str] = None,
    icon: Optional[str] = None,
) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "id": item_id,
        "kind": kind,
        "name": name,
        "description": description,
        # `desc` is kept for compatibility with hugagent-ui-react type expectations.
        "desc": description,
        "enabled": bool(enabled),
        "version": version,
    }
    if isinstance(config, dict) and config:
        data["config"] = config
    if detail:
        data["detail"] = detail
    if icon:
        data["icon"] = icon
    return data


def merge_items_by_id(
    base_items: List[Dict[str, Any]], db_items: List[Dict[str, Any]], key: str = "id"
) -> List[Dict[str, Any]]:
    """Merge DB items into a catalog bucket by id.

    Existing static ids keep their original position, but DB metadata/enabled
    state wins. New DB-only ids are appended in the order provided by callers.
    ``key`` names the identity field, for buckets keyed by something other than
    ``id`` (agents by ``agent_id``, plugins by ``slug`` — a plugin's install id
    differs between the device copy and the cloud copy, its slug does not).
    """
    merged: List[Dict[str, Any]] = [
        dict(item) for item in base_items if isinstance(item, dict) and item.get(key)
    ]
    index = {str(item.get(key)): i for i, item in enumerate(merged)}
    for item in db_items:
        item_id = str(item.get(key, "")).strip()
        if not item_id:
            continue
        if item_id in index:
            merged[index[item_id]] = {**merged[index[item_id]], **item}
        else:
            index[item_id] = len(merged)
            merged.append(dict(item))
    return merged
