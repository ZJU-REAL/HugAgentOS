"""catalog.json over the shipped defaults: loaded, cached and written here.

On deployments with object storage the administrator's choices live in the database
instead of the file (``persistence.py``).
"""

from __future__ import annotations

import copy
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.capabilities.catalog import migration, persistence
from core.capabilities.catalog.details import attach_runtime_details
from core.capabilities.catalog.items import catalog_item
from core.capabilities.constants import CATALOG_BUCKETS
from core.capabilities.skills.backends.filesystem import FilesystemBackend
from core.capabilities.skills.skill_spec import load_skill_metadata_from_file
from core.capabilities.skills.store.sources import builtin_root
from core.foundation.config.display_names import MCP_SERVER_DESCRIPTIONS, MCP_SERVER_DISPLAY_NAMES
from core.foundation.config.mcp_config import MCP_SERVERS
from core.foundation.db.revisions import capability_revision
from core.foundation.harness.constants import MCP_CHANGED
from core.foundation.harness.registry.cache_invalidation import cache_invalidators

_LOGGER = logging.getLogger(__name__)

_CATALOG_PATH = Path(
    os.environ.get(
        "CATALOG_PATH",
        str(Path(__file__).resolve().parents[2] / "foundation" / "config" / "catalog.json"),
    )
)

# {include_runtime_details: (source key, catalog)}
_catalog_cache: Dict[bool, Tuple[Any, Dict[str, Any]]] = {}
# Built from code only; kept once a build has read every source.
_kept_defaults: Optional[Dict[str, Any]] = None


def invalidate_catalog_cache() -> None:
    _catalog_cache.clear()


cache_invalidators().register(MCP_CHANGED, "catalog", invalidate_catalog_cache)


def write_catalog(
    data: Dict[str, Any], *, kind: Optional[str] = None, item_id: Optional[str] = None
) -> None:
    if persistence.enabled():
        persistence.save(data, kind=kind, item_id=item_id)
    else:
        _CATALOG_PATH.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    invalidate_catalog_cache()


def _load_builtin_skill_metadata() -> Tuple[List[Any], bool]:
    """Metadata of the skills shipped with the code; ``(metadata, complete)``.

    Skills in the database are not repository defaults, so the skill loader is not asked.
    ``complete`` is False when any SKILL.md could not be read.
    """
    metadata: List[Any] = []
    complete = True
    for skill_info in FilesystemBackend(builtin_root(), "built-in").list_skill_files():
        try:
            metadata.append(load_skill_metadata_from_file(skill_info.file_path))
        except Exception as e:
            complete = False
            _LOGGER.warning(
                "Failed to load built-in skill metadata from %s: %s", skill_info.file_path, e
            )
    return metadata, complete


def _build_repository_defaults() -> Tuple[Dict[str, Any], bool]:
    """``(defaults, complete)``: complete is False when a source could not be read."""
    mcp_items = [
        catalog_item(
            item_id=k,
            kind="mcp_server",
            name=MCP_SERVER_DISPLAY_NAMES.get(k, k),
            description=MCP_SERVER_DESCRIPTIONS.get(
                k, f"MCP 服务：{MCP_SERVER_DISPLAY_NAMES.get(k, k)}"
            ),
            enabled=True,
            config={"server": k},
        )
        for k in MCP_SERVERS
    ]

    builtin_skills, complete = _load_builtin_skill_metadata()
    skill_items = [
        catalog_item(
            item_id=metadata.id,
            kind="tool_bundle",
            name=metadata.name,
            description=metadata.description,
            enabled=True,
            version=metadata.version,
            config={"tags": metadata.tags},
        )
        for metadata in builtin_skills
    ]
    if not skill_items:
        skill_items = [
            catalog_item(
                item_id="report_generation_bundle",
                kind="tool_bundle",
                name="Report Generation Bundle",
                description="Builtin report generation capability bundle.",
                enabled=True,
                config={"bundle": "reporting"},
            )
        ]

    return {
        "skills": skill_items,
        "agents": [],
        "mcp": mcp_items,
        "kb": [],
    }, complete


def _repository_defaults() -> Tuple[Dict[str, Any], bool]:
    """``(defaults, complete)``, built once per process: they depend on code only.

    ``MCP_SERVERS`` is fixed at import and built-in skills ship with the code.
    A build that could not read one of them is used but not kept, so the next
    read builds them again.
    """
    global _kept_defaults
    if _kept_defaults is not None:
        return _kept_defaults, True
    defaults, complete = _build_repository_defaults()
    if complete:
        _kept_defaults = defaults
    return defaults, complete


def _reconcile(data: Dict[str, Any], defaults: Dict[str, Any]) -> None:
    """Make ``data`` hold exactly the default items, keeping its own order and values."""
    for bucket in CATALOG_BUCKETS:
        missing = {item["id"]: item for item in defaults[bucket]}
        kept = [
            {**default, **item}
            for item in data[bucket]
            if (default := missing.pop(item["id"], None)) is not None
        ]
        data[bucket] = kept + list(missing.values())
    # Detail fields are derived at read time for skills/mcp and never persisted.
    for item in data["skills"] + data["mcp"]:
        item.pop("detail", None)


def _static_catalog(defaults: Dict[str, Any], *, file_present: bool) -> Dict[str, Any]:
    """catalog.json reconciled with ``defaults``, which the answer takes over."""
    if not file_present:
        return defaults
    try:
        raw = _CATALOG_PATH.read_text(encoding="utf-8")
        stored = json.loads(raw) if raw.strip() else {}
        if not isinstance(stored, dict):
            raise ValueError("catalog must be a JSON object")
        data = migration.normalize(stored, defaults)
    except (OSError, ValueError, TypeError):
        return defaults
    _reconcile(data, defaults)
    return data


def _source_key() -> Tuple[str, Optional[Tuple[int, int]], Optional[str]]:
    """What the cached catalog is derived from: the file, its stat signature, the revision."""
    try:
        stat = _CATALOG_PATH.stat()
        signature: Optional[Tuple[int, int]] = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        signature = None
    return str(_CATALOG_PATH), signature, capability_revision.current_revision()


def shared_catalog(*, include_runtime_details: bool = True, fresh: bool = False) -> Dict[str, Any]:
    """The cached catalog itself, for readers that never modify it.

    It is kept until a source changes (``_source_key``). ``fresh`` skips the cached copy
    (and refreshes it) for callers that must observe the latest administrator choices.
    """
    key = _source_key()
    cached = _catalog_cache.get(include_runtime_details)
    if not fresh and cached is not None and cached[0] == key:
        return cached[1]

    defaults, complete = _repository_defaults()
    data = _static_catalog(copy.deepcopy(defaults), file_present=key[1] is not None)
    if persistence.enabled():
        persistence.apply(data)
    if include_runtime_details:
        attach_runtime_details(data)
    # A catalog built from degraded defaults (a source unreadable just now) is served but
    # not kept, and the next read retries them.
    if complete:
        _catalog_cache[include_runtime_details] = (key, data)
    return data


def load_catalog(*, include_runtime_details: bool = True, fresh: bool = False) -> Dict[str, Any]:
    """``shared_catalog`` as a copy the caller may modify."""
    return copy.deepcopy(
        shared_catalog(include_runtime_details=include_runtime_details, fresh=fresh)
    )
