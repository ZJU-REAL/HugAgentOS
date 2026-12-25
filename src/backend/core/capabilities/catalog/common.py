"""Catalog item construction and file access, shared without import cycles."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

CATALOG_PATH = Path(os.environ.get("CATALOG_PATH", str(Path(__file__).resolve().parents[2] / "config" / "catalog.json")))


_ITEM_KIND = {"agents": "subagent", "mcp": "mcp_server", "kb": "knowledge_base"}


def _bucket_item_kind(bucket: str) -> str:
    """The item ``kind`` a catalog bucket holds."""
    return _ITEM_KIND.get(bucket, "tool_bundle")


def _normalize_kind(kind: str) -> str:
    raw = (kind or "").strip().lower()
    alias = {
        "skill": "skills",
        "agent": "agents",
        "subagent": "agents",
        "subagents": "agents",
        "mcp_server": "mcp",
        "mcp_servers": "mcp",
        "knowledge_base": "kb",
    }
    return alias.get(raw, raw)


def _item(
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


def _read_raw_catalog() -> Dict[str, Any]:
    raw = CATALOG_PATH.read_text(encoding="utf-8")
    data = json.loads(raw) if raw.strip() else {}
    if not isinstance(data, dict):
        raise ValueError("catalog must be a JSON object")
    return data
