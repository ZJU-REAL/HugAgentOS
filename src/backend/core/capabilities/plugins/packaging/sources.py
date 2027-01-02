"""Locate plugin bundles on disk and derive namespaced component ids."""

from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.capabilities.plugins.packaging.importer import (
    ext_or_top,
    find_mcp_map,
    manifest_extensions,
    skill_dirs,
)
from core.capabilities.skills.installation import compute_install_id
from core.foundation.infra.failures import record_best_effort_failure
from extensions.paths import PLUGINS_DIR

PLUGIN_SOURCE_DIRS = (PLUGINS_DIR / "default", PLUGINS_DIR / "marketplace")


def iter_plugin_dirs():
    """Iterate over all plugin bundle directories containing plugin.json under default + marketplace."""
    for root in PLUGIN_SOURCE_DIRS:
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if child.is_dir() and (child / "plugin.json").is_file():
                yield child


def resolve_plugin_dir(slug: str) -> Optional[Path]:
    """Locate a plugin bundle directory by slug in default / marketplace (default takes precedence)."""
    if not slug or "/" in slug or ".." in slug:
        return None
    for root in PLUGIN_SOURCE_DIRS:
        d = root / slug
        if d.is_dir() and (d / "plugin.json").is_file():
            return d
    return None


def make_plugin_install_id(slug: str, owner_user_id: Optional[str]) -> str:
    return f"{slug}@{owner_user_id or 'global'}"


def _sanitize_id(value: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", value.lower()).strip("-") or "x"


def _sanitize_component_id(value: str, maxlen: int) -> str:
    """Sanitize a namespaced component id without creating truncation collisions."""
    normalized = _sanitize_id(value)
    if len(normalized) <= maxlen:
        return normalized
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:8]
    prefix = normalized[: maxlen - len(digest) - 1].rstrip("-")
    return f"{prefix}-{digest}"


def make_skill_id(slug: str, skill_name: str, owner_user_id: Optional[str]) -> str:
    """Namespaced skill id: {slug}-{skill} (+ user fingerprint). Constrained by _ID_RE (<=63)."""
    return compute_install_id(_sanitize_component_id(f"{slug}-{skill_name}", 50), owner_user_id)


def make_server_id(slug: str, server_name: str, owner_user_id: Optional[str]) -> str:
    """Namespaced MCP server id: {slug}-{server} (+ user fingerprint), same rules as skill ids."""
    return compute_install_id(_sanitize_component_id(f"{slug}-{server_name}", 80), owner_user_id)


def builtin_plugin_component_ids() -> Tuple[set, set]:
    """Component ids provided by builtin plugin bundles (``extensions/plugins/{default,marketplace}``).

    Returns ``(skill_ids, mcp_ids)`` from a pure filesystem scan: the standard
    manifest carries no ``components`` list. Even when **not installed**, these
    components surface as first-class entries via static paths (e.g. MCP via
    ``_ports.py`` → catalog.json), so callers use this to show them only under
    "Plugins", complementing the DB source (``AdminMcpServer.source_plugin``).

    Bundles change only with a deployment, so each process scans them once.
    """
    skill_ids, mcp_ids = _bundled_component_ids(PLUGIN_SOURCE_DIRS)
    return set(skill_ids), set(mcp_ids)


@lru_cache(maxsize=4)
def _bundled_component_ids(_source_dirs: Tuple[Path, ...]) -> Tuple[frozenset, frozenset]:
    skill_ids: set = set()
    mcp_ids: set = set()
    for child in iter_plugin_dirs():
        skill_ids.update(c.name for c in skill_dirs(child))
        try:
            m = json.loads((child / "plugin.json").read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            m = {}
        try:
            mcp_ids.update(find_mcp_map(child, m if isinstance(m, dict) else {}).keys())
        except Exception as fallback_error:  # noqa: BLE001
            record_best_effort_failure('core.capabilities.plugins.packaging.sources:builtin_plugin_component_ids', fallback_error)
    return frozenset(skill_ids), frozenset(mcp_ids)


def scan_native_manifest(plugin_dir: Path) -> Optional[Dict[str, Any]]:
    """Lightweight read of a builtin plugin bundle's metadata (no full normalize).

    Standard manifests carry no display fields — display metadata is overlaid
    later from resolve_market_meta; platform fields are read from the extension
    namespace (legacy top-level as fallback).
    """
    try:
        m = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(m, dict) or not m.get("name"):
        return None
    ext = manifest_extensions(m)
    admin_config = ext_or_top(m, ext, "admin_config")
    return {
        "slug": _sanitize_id(str(m["name"]))[:100],
        "name": str(m.get("display_name") or m.get("name")),
        "version": str(m.get("version") or "1.0.0"),
        "description": str(m.get("description") or ""),
        "category": str(m.get("category") or ""),
        "icon": m.get("icon"),
        "skills_count": len(skill_dirs(plugin_dir)),
        "required_secrets": list(ext_or_top(m, ext, "required_secrets") or []),
        "has_admin_config": isinstance(admin_config, dict) and bool(admin_config.get("fields")),
    }


def component_keys(components: Dict[str, Any], kind: str) -> List[str]:
    """Project declarative component entries to IDs for legacy catalog operations.

    Keep InstalledPlugin.component_ids unchanged: version/required/platform
    fields belong to the exported definition and runtime dependency closure.
    """
    values = components.get(kind) or []
    if not isinstance(values, list):
        values = [values]
    keys = []
    for value in values:
        if isinstance(value, dict):
            value = (
                value.get("id")
                or value.get("key")
                or value.get("skill_id")
                or value.get("server_id")
                or value.get("agent_id")
            )
        if isinstance(value, str) and value and value not in keys:
            keys.append(value)
    return keys
