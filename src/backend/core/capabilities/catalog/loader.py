"""Static catalog loading, caching, and explicit persistence."""

from __future__ import annotations

import copy
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from core.capabilities.catalog import common as catalog_common
from core.capabilities.catalog.common import _item, _read_raw_catalog

_LOGGER = logging.getLogger(__name__)

# ── In-memory catalog cache (keyed by its sources) ─────────────────────────


def invalidate_catalog_cache() -> None:
    process_state().CATALOG_CACHE.clear()


def _write_catalog(data: Dict[str, Any]) -> None:
    from core.capabilities.catalog import persistence

    if persistence.enabled():
        persistence.save(data)
    else:
        _write_catalog_file(data)
    invalidate_catalog_cache()


def _write_catalog_file(data: Dict[str, Any]) -> None:
    catalog_common.CATALOG_PATH.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


# ── Default catalog construction ───────────────────────────────────────────


def _load_builtin_skill_metadata() -> Tuple[List[Any], bool]:
    """Load metadata from repository built-in skills only; ``(metadata, complete)``.

    The global multi-source loader also sees DB/admin/user/project skills. Those
    are runtime capabilities and must not become repository catalog defaults.
    ``complete`` is False when the loader or any SKILL.md could not be read.
    """
    try:
        from core.capabilities.skills.backends.filesystem import FilesystemBackend
        from core.capabilities.skills.config import get_default_skill_sources
        from core.capabilities.skills.registry import _load_skill_metadata_from_file
    except Exception as e:
        _LOGGER.warning("Failed to import built-in skill loader: %s", e)
        return [], False

    builtin_source = next(
        (src for src in get_default_skill_sources() if src.name == "built-in"),
        None,
    )
    if builtin_source is None:
        return [], True

    backend = FilesystemBackend(
        root_dir=builtin_source.root_dir,
        source_name=builtin_source.name,
        priority=builtin_source.priority,
    )
    metadata: List[Any] = []
    complete = True
    for skill_info in backend.list_skill_files():
        try:
            metadata.append(_load_skill_metadata_from_file(skill_info.file_path))
        except Exception as e:
            complete = False
            _LOGGER.warning(
                "Failed to load built-in skill metadata from %s: %s", skill_info.file_path, e
            )
    return metadata, complete


def _default_catalog() -> Dict[str, Any]:
    """The repository default catalog; the caller owns the returned copy."""
    return copy.deepcopy(_repository_defaults())


def _repository_defaults() -> Dict[str, Any]:
    """The defaults, built once per process: they depend on code only.

    ``MCP_SERVERS`` is fixed at import and built-in skills ship with the code.
    A build that could not read one of them is used but not kept, so the next
    read builds them again.
    """
    state = process_state()
    if state.REPOSITORY_DEFAULTS is None:
        defaults, complete = _build_repository_defaults()
        if not complete:
            return defaults
        state.REPOSITORY_DEFAULTS = defaults
    return state.REPOSITORY_DEFAULTS


def _build_repository_defaults() -> Tuple[Dict[str, Any], bool]:
    """``(defaults, complete)``: complete is False when a source could not be read."""
    complete = True
    # Import lazily to avoid any startup surprises.
    try:
        from core.config.mcp_config import MCP_SERVERS
        mcp_servers = MCP_SERVERS
    except Exception as e:
        _LOGGER.warning(f"Failed to load MCP servers: {e}")
        mcp_servers = {}
        complete = False

    # Build MCP items from mcp_config.py with auto-extracted detail field
    try:
        from core.config.display_names import MCP_SERVER_DESCRIPTIONS as _MCP_ZH_DESC
        from core.config.display_names import MCP_SERVER_DISPLAY_NAMES as _MCP_ZH_NAMES
    except Exception:
        _MCP_ZH_NAMES = {}
        _MCP_ZH_DESC = {}
        complete = False

    mcp_items = [
        _item(
            item_id=k, kind="mcp_server", name=_MCP_ZH_NAMES.get(k, k),
            description=_MCP_ZH_DESC.get(k, f"MCP 服务：{_MCP_ZH_NAMES.get(k, k)}"),
            enabled=True, config={"server": k},
        )
        for k in mcp_servers
    ]

    skill_items: List[Dict[str, Any]] = []
    builtin_skills, skills_complete = _load_builtin_skill_metadata()
    complete = complete and skills_complete
    for metadata in builtin_skills:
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
    }, complete


# ── Dynamic spec loading ──────────────────────────────────────────────────


# ── Sync & attach ─────────────────────────────────────────────────────────


def _strip_static_detail_fields(data: Dict[str, Any]) -> bool:
    changed = False
    for key in ("skills", "mcp"):
        for item in (data.get(key) if isinstance(data.get(key), list) else ()):
            if isinstance(item, dict) and "detail" in item:
                item.pop("detail", None)
                changed = True
    return changed


def _filter_to_static_defaults(data: Dict[str, Any], defaults: Dict[str, Any]) -> None:
    for key in ("skills", "agents", "mcp", "kb"):
        default_items = [it for it in defaults.get(key, []) if isinstance(it, dict)]
        default_by_id = {iid: copy.deepcopy(it) for it in default_items if (iid := str(it.get("id", "")).strip())}
        if not default_by_id:
            data[key] = []
            continue
        source_items = data.get(key) if isinstance(data.get(key), list) else []
        filtered, seen = [], set()
        for raw_item in source_items:
            if isinstance(raw_item, dict) and (iid := str(raw_item.get("id", "")).strip()) in default_by_id and iid not in seen:
                filtered.append({**copy.deepcopy(default_by_id[iid]), **raw_item})
                seen.add(iid)
        for item in default_items:
            if (iid := str(item.get("id", "")).strip()) and iid not in seen:
                filtered.append(copy.deepcopy(item))
        data[key] = filtered


def ensure_default_catalog() -> Dict[str, Any]:
    from core.capabilities.catalog import persistence

    if persistence.enabled():
        return load_catalog()
    if not catalog_common.CATALOG_PATH.exists():
        cat = _default_catalog()
        _write_catalog_file(cat)
        invalidate_catalog_cache()
        return cat
    return load_catalog()


def load_catalog(*, include_runtime_details: bool = True, fresh: bool = False) -> Dict[str, Any]:
    """Load catalog.json; if missing or invalid, recreate defaults.

    Results are cached in-memory until a source changes (see the module
    docstring). ``fresh`` skips the cached copy (and refreshes it) for callers
    that must observe the latest administrator choices. The caller owns the
    returned copy.
    """
    return copy.deepcopy(shared_catalog(include_runtime_details=include_runtime_details, fresh=fresh))


def _source_key() -> Tuple[str, Optional[Tuple[int, int]], Optional[str]]:
    """What the cached catalog is derived from: the file, its stat signature, the revision."""
    from core.db.capability_revision import current_revision

    path = catalog_common.CATALOG_PATH
    try:
        stat = path.stat()
        signature: Optional[Tuple[int, int]] = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        signature = None
    return str(path), signature, current_revision()


def _static_catalog(file_present: bool) -> Dict[str, Any]:
    """catalog.json reconciled with the repository defaults."""
    from core.capabilities.catalog import migration

    defaults = _default_catalog()
    if not file_present:
        return defaults
    try:
        data = migration.normalize(_read_raw_catalog())
    except (OSError, ValueError, TypeError):
        return defaults
    _filter_to_static_defaults(data, defaults)
    # Detail fields are derived at read time for skills/mcp and never persisted.
    _strip_static_detail_fields(data)
    return data


def shared_catalog(*, include_runtime_details: bool = True, fresh: bool = False) -> Dict[str, Any]:
    """The cached catalog itself, for readers that never modify it.

    Lookups made several times per agent assembly read ids from it without
    copying the whole document each time.
    """
    key = _source_key()
    cached = process_state().CATALOG_CACHE.get(include_runtime_details)
    if not fresh and cached is not None and cached[0] == key:
        return cached[1]

    state = process_state()
    if state.REPOSITORY_DEFAULTS is None:
        _repository_defaults()
    # Defaults once complete stay so; checked before the build, so a catalog
    # built from degraded defaults (a source unreadable just now) is served but
    # not kept, and the next read retries them.
    keep = state.REPOSITORY_DEFAULTS is not None
    data = _static_catalog(file_present=key[1] is not None)
    from core.capabilities.catalog import persistence
    if persistence.enabled():
        persistence.apply(data)
    if include_runtime_details:
        from core.capabilities.catalog.details import _attach_runtime_details

        _attach_runtime_details(data)

    if keep:
        state.CATALOG_CACHE[include_runtime_details] = (key, data)
    return data


@dataclass
class LoaderState:
    # include_runtime_details -> (source key, catalog)
    CATALOG_CACHE: Dict[bool, Tuple[Any, Dict[str, Any]]] = field(default_factory=lambda: {})
    # Built from code only; set once a build read every source.
    REPOSITORY_DEFAULTS: Optional[Dict[str, Any]] = None


_STATE = LoaderState()


def process_state() -> LoaderState:
    return _STATE
