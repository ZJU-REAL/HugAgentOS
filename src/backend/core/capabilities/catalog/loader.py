"""Static catalog loading, caching, and explicit persistence.

Handles reading catalog.json from disk, building the default catalog
from repository built-ins, TTL-based in-memory caching, and explicit
admin writes. Database capabilities are merged at read time by
``catalog_runtime`` and are not written back to this file.
"""

from __future__ import annotations

import copy
import json
import logging
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, Dict, List

from core.capabilities.catalog import common as catalog_common
from core.capabilities.catalog.common import _item, _read_raw_catalog

_LOGGER = logging.getLogger(__name__)

# ── In-memory catalog cache (TTL-based) ────────────────────────────────────
  # key = include_runtime_details

_CATALOG_CACHE_TTL: float = 10.0  # seconds


def invalidate_catalog_cache() -> None:
    """Clear the in-memory catalog cache (call after writes)."""
    process_state().CATALOG_CACHE.clear()
    process_state().CATALOG_CACHE_TIME.clear()


def _write_catalog(data: Dict[str, Any]) -> None:
    from core.capabilities.catalog import persistence
    if persistence.enabled():
        persistence.save(data)
    else:
        catalog_common.CATALOG_PATH.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    invalidate_catalog_cache()


# ── Default catalog construction ───────────────────────────────────────────


def _load_builtin_skill_metadata() -> List[Any]:
    """Load metadata from repository built-in skills only.

    The global multi-source loader also sees DB/admin/user/project skills. Those
    are runtime capabilities and must not become repository catalog defaults.
    """
    try:
        from core.capabilities.skills.backends.filesystem import FilesystemBackend
        from core.capabilities.skills.config import get_default_skill_sources
        from core.capabilities.skills.registry import _load_skill_metadata_from_file
    except Exception as e:
        _LOGGER.warning("Failed to import built-in skill loader: %s", e)
        return []

    builtin_source = next(
        (src for src in get_default_skill_sources() if src.name == "built-in"),
        None,
    )
    if builtin_source is None:
        return []

    backend = FilesystemBackend(
        root_dir=builtin_source.root_dir,
        source_name=builtin_source.name,
        priority=builtin_source.priority,
    )
    metadata: List[Any] = []
    for skill_info in backend.list_skill_files():
        try:
            metadata.append(_load_skill_metadata_from_file(skill_info.file_path))
        except Exception as e:
            _LOGGER.warning(
                "Failed to load built-in skill metadata from %s: %s", skill_info.file_path, e
            )
    return metadata


def _default_catalog() -> Dict[str, Any]:
    # Import lazily to avoid any startup surprises.
    try:
        from core.config.mcp_config import MCP_SERVERS

        mcp_servers = MCP_SERVERS
    except Exception as e:
        _LOGGER.warning(f"Failed to load MCP servers: {e}")
        mcp_servers = {}

    # Build MCP items from mcp_config.py with auto-extracted detail field
    try:
        from core.config.display_names import MCP_SERVER_DESCRIPTIONS as _MCP_ZH_DESC
        from core.config.display_names import MCP_SERVER_DISPLAY_NAMES as _MCP_ZH_NAMES
    except Exception:
        _MCP_ZH_NAMES = {}
        _MCP_ZH_DESC = {}

    mcp_items = [
        _item(
            item_id=k,
            kind="mcp_server",
            name=_MCP_ZH_NAMES.get(k, k),
            description=_MCP_ZH_DESC.get(k, f"MCP 服务：{_MCP_ZH_NAMES.get(k, k)}"),
            enabled=True,
            config={"server": k},
        )
        for k in mcp_servers.keys()
    ]

    skill_items: List[Dict[str, Any]] = []
    for metadata in _load_builtin_skill_metadata():
        skill_items.append(
            _item(
                item_id=metadata.id,
                kind="tool_bundle",
                name=metadata.name,
                description=metadata.description,
                enabled=True,
                version=metadata.version,
                config={"tags": metadata.tags},
            )
        )
    if not skill_items:
        skill_items = [
            _item(
                item_id="report_generation_bundle",
                kind="tool_bundle",
                name="Report Generation Bundle",
                description="Builtin report generation capability bundle.",
                enabled=True,
                config={"bundle": "reporting"},
            )
        ]

    agent_items: List[Dict[str, Any]] = []

    return {
        "skills": skill_items,
        "agents": agent_items,
        "mcp": mcp_items,
        "kb": [],
    }


# ── Dynamic spec loading ──────────────────────────────────────────────────


# ── Sync & attach ─────────────────────────────────────────────────────────


def _strip_static_detail_fields(data: Dict[str, Any]) -> bool:
    """Remove persisted detail fields for dynamic-detail kinds (skills/mcp)."""
    changed = False
    for key in ("skills", "mcp"):
        node = data.get(key)
        if not isinstance(node, list):
            continue
        for item in node:
            if isinstance(item, dict) and "detail" in item:
                item.pop("detail", None)
                changed = True
    return changed


def _filter_to_static_defaults(data: Dict[str, Any], defaults: Dict[str, Any]) -> None:
    """Keep only repository default item ids in static catalog buckets.

    Older deployments may have a persisted ``CATALOG_PATH`` file that was
    materialized from DB/admin/plugin sources. Runtime reads should ignore
    those historical rows without rewriting the file.
    """
    for key in ("skills", "agents", "mcp", "kb"):
        default_items = [it for it in defaults.get(key, []) if isinstance(it, dict)]
        default_by_id = {
            str(it.get("id", "")).strip(): copy.deepcopy(it)
            for it in default_items
            if str(it.get("id", "")).strip()
        }
        if not default_by_id:
            data[key] = []
            continue

        source_items = data.get(key)
        if not isinstance(source_items, list):
            source_items = []

        filtered: List[Dict[str, Any]] = []
        seen: set[str] = set()
        for raw_item in source_items:
            if not isinstance(raw_item, dict):
                continue
            item_id = str(raw_item.get("id", "")).strip()
            if not item_id or item_id in seen or item_id not in default_by_id:
                continue
            filtered.append({**copy.deepcopy(default_by_id[item_id]), **raw_item})
            seen.add(item_id)

        for item in default_items:
            item_id = str(item.get("id", "")).strip()
            if item_id and item_id not in seen:
                filtered.append(copy.deepcopy(item))

        data[key] = filtered


# ── Full catalog load (with cache) ────────────────────────────────────────


def ensure_default_catalog() -> Dict[str, Any]:
    """Create catalog.json with repository defaults if missing; return loaded catalog."""
    from core.capabilities.catalog import persistence
    if persistence.enabled():
        return load_catalog()
    if not catalog_common.CATALOG_PATH.exists():
        cat = _default_catalog()
        catalog_common.CATALOG_PATH.write_text(
            json.dumps(cat, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        invalidate_catalog_cache()
        return cat

    return load_catalog()


def load_catalog(*, include_runtime_details: bool = True, fresh: bool = False) -> Dict[str, Any]:
    """Load catalog.json; if missing or invalid, recreate defaults.

    Results are cached in-memory for up to ``_CATALOG_CACHE_TTL`` seconds to
    avoid repeated disk I/O and dynamic source loading on every request.
    ``fresh`` skips the cached copy (and refreshes it) for callers that must
    observe the latest administrator choices. The caller owns the returned copy.
    """
    return copy.deepcopy(shared_catalog(include_runtime_details=include_runtime_details, fresh=fresh))


def shared_catalog(*, include_runtime_details: bool = True, fresh: bool = False) -> Dict[str, Any]:
    """The cached catalog itself, for readers that never modify it.

    Lookups made several times per agent assembly read ids from it without
    copying the whole document each time.
    """
    from core.capabilities.catalog.migration import _migrate_legacy_shape

    now = monotonic()
    cached_time = process_state().CATALOG_CACHE_TIME.get(include_runtime_details, 0.0)
    if (not fresh and include_runtime_details in process_state().CATALOG_CACHE
            and (now - cached_time) < _CATALOG_CACHE_TTL):
        return process_state().CATALOG_CACHE[include_runtime_details]

    if catalog_common.CATALOG_PATH.exists():
        try:
            data = _migrate_legacy_shape(_read_raw_catalog())
        except (OSError, ValueError, TypeError):
            data = _default_catalog()
    else:
        data = _default_catalog()

    # Ensure required top-level keys exist and keep arrays.
    defaults = _default_catalog()
    for key in ("skills", "agents", "mcp", "kb"):
        if key not in data:
            data[key] = defaults[key]
        if not isinstance(data.get(key), list):
            data[key] = []
    _filter_to_static_defaults(data, defaults)

    # Do not persist static detail fields for skills/mcp.  This cleanup is kept
    # in-memory here; explicit admin operations remain the only catalog writers.
    _strip_static_detail_fields(data)
    from core.capabilities.catalog import persistence
    if persistence.enabled():
        persistence.apply(data)

    if include_runtime_details:
        from core.capabilities.catalog.details import _attach_runtime_details

        _attach_runtime_details(data)

    process_state().CATALOG_CACHE[include_runtime_details] = data
    process_state().CATALOG_CACHE_TIME[include_runtime_details] = monotonic()
    return data


@dataclass
class LoaderState:
    CATALOG_CACHE: Dict[bool, Dict[str, Any]] = field(default_factory=lambda: {})
    CATALOG_CACHE_TIME: Dict[bool, float] = field(default_factory=lambda: {})


_STATE = LoaderState()


def process_state() -> LoaderState:
    return _STATE
