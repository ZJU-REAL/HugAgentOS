"""List the MCP servers, skills, plugins and knowledge spaces an agent may bind."""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import or_

logger = logging.getLogger(__name__)


def _visible_to(model, owner_user_id: Optional[str]):
    """Shared rows, plus the owner's private ones."""
    if not owner_user_id:
        return model.owner_user_id.is_(None)
    return or_(model.owner_user_id.is_(None), model.owner_user_id == owner_user_id)


def _plugins(db, owner_user_id: Optional[str]) -> Tuple[List[Dict[str, Any]], Set[str], Set[str]]:
    """``(plugins, their skill ids, their MCP ids)``.

    A plugin may exist both globally (install_id=slug@global) and privately
    (slug@<uid>). List one per slug, preferring the private version: its
    components carry the user's fingerprint and match their sandbox credentials.
    The component ids still come from **all** rows, so the loose lists exclude
    both versions' components.
    """
    from core.db.models import InstalledPlugin

    try:
        rows = (
            db.query(
                InstalledPlugin.install_id,
                InstalledPlugin.name,
                InstalledPlugin.description,
                InstalledPlugin.owner_user_id,
                InstalledPlugin.component_ids,
            )
            .filter(_visible_to(InstalledPlugin, owner_user_id))
            .order_by(InstalledPlugin.created_at.desc())
            .all()
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Failed to list installed plugins: %s", exc)
        rows = []

    skill_ids: Set[str] = set()
    mcp_ids: Set[str] = set()
    by_slug: Dict[str, Tuple[bool, Dict[str, Any]]] = {}
    for row in rows:
        components = row.component_ids or {}
        row_skills = list(components.get("skills") or [])
        row_mcps = list(components.get("mcp") or [])
        skill_ids.update(row_skills)
        mcp_ids.update(row_mcps)
        slug = (row.install_id or "").rsplit("@", 1)[0]
        owned = bool(owner_user_id) and row.owner_user_id == owner_user_id
        existing = by_slug.get(slug)
        if existing is None or (owned and not existing[0]):
            by_slug[slug] = (
                owned,
                {
                    "id": row.install_id,
                    "name": row.name,
                    "description": row.description or "",
                    "skill_count": len(row_skills),
                    "mcp_count": len(row_mcps),
                },
            )

    # Built-in plugin MCPs can also be present in the static catalog without
    # a source_plugin DB row.  They still belong under the plugin selector,
    # not the loose MCP selector.
    try:
        from core.capabilities.plugins.management import builtin_plugin_component_ids

        mcp_ids.update(builtin_plugin_component_ids()[1])
    except Exception as exc:  # noqa: BLE001
        logger.debug("Failed to load built-in plugin MCP ids: %s", exc)
    return [item for _, item in by_slug.values()], skill_ids, mcp_ids


def _enabled_mcp_ids(db, owner_user_id: Optional[str]) -> Optional[Set[str]]:
    """MCPs already enabled for the user's main agent; None when unknown.

    Display metadata only: disabled options remain bindable.
    """
    if not owner_user_id:
        return None
    try:
        from core.capabilities.catalog.resolver import resolve_all_runtime_enabled

        resolved = resolve_all_runtime_enabled(db, owner_user_id)[2]
        return None if resolved is None else set(resolved)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Failed to resolve user MCP enablement: %s", exc)
        return None


def _mcp_servers(db, owner_user_id: Optional[str], plugin_mcp_ids: Set[str]) -> List[Dict[str, Any]]:
    from core.db.models import AdminMcpServer

    enabled_ids = _enabled_mcp_ids(db, owner_user_id)

    def enabled(server_id: str, default: Any) -> bool:
        return server_id in enabled_ids if enabled_ids is not None else bool(default)

    rows = (
        db.query(
            AdminMcpServer.server_id,
            AdminMcpServer.display_name,
            AdminMcpServer.description,
            AdminMcpServer.is_enabled,
            AdminMcpServer.owner_user_id,
        )
        .filter(
            # Other users' private rows (their copies of the same plugins) must not leak in.
            _visible_to(AdminMcpServer, owner_user_id),
            # Unlike plugin_mcp_ids alone, this also excludes orphaned plugin rows.
            AdminMcpServer.source_plugin.is_(None),
        )
        .order_by(AdminMcpServer.sort_order)
        .all()
    )
    listed: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        # A global false is an administrator lock.  A private false is the
        # owner's personal off state and remains eligible for an explicit
        # sub-agent binding.
        if row.owner_user_id is None and not row.is_enabled:
            continue
        if row.server_id in plugin_mcp_ids:
            continue
        listed[row.server_id] = {
            "id": row.server_id,
            "name": row.display_name,
            "description": row.description,
            "enabled": enabled(row.server_id, row.is_enabled),
        }

    # Some built-in MCP entries are catalog-defined and do not
    # necessarily have a same-named AdminMcpServer row.  Include every
    # administrator-enabled catalog item so the selector is complete.
    try:
        from core.capabilities.catalog.runtime import get_runtime_catalog

        for item in get_runtime_catalog(db, include_runtime_details=False).get("mcp") or []:
            item_id = str(item.get("id") or "").strip()
            if not item_id or item_id in listed or item_id in plugin_mcp_ids or not item.get("enabled", True):
                continue
            listed[item_id] = {
                "id": item_id,
                "name": item.get("name") or item_id,
                "description": item.get("description") or item.get("desc") or "",
                "enabled": enabled(item_id, True),
            }
    except Exception as exc:  # noqa: BLE001
        logger.debug("Failed to load catalog MCP resources: %s", exc)
    return list(listed.values())


def _skills(db, owner_user_id: Optional[str], plugin_skill_ids: Set[str]) -> List[Dict[str, Any]]:
    from core.db.models import AdminSkill

    # The skill loader sees **every** ready skill, including other users' private
    # skills and those their plugins installed, which plugin_skill_ids (plugins
    # visible to this user) misses. Exclude both kinds from AdminSkill directly.
    excluded = set(plugin_skill_ids)
    listed: Dict[str, Dict[str, Any]] = {}
    try:
        # Listed columns only: a full row carries the skill's text and every attachment.
        rows = (
            db.query(
                AdminSkill.skill_id,
                AdminSkill.display_name,
                AdminSkill.description,
                AdminSkill.is_enabled,
                AdminSkill.source_plugin,
                AdminSkill.owner_user_id,
            )
            .order_by(AdminSkill.updated_at.desc())
            .all()
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Failed to list database skills: %s", exc)
        rows = []
    for row in rows:
        if row.source_plugin or (row.owner_user_id and row.owner_user_id != owner_user_id):
            excluded.add(row.skill_id)
        elif row.is_enabled and row.skill_id not in excluded:
            listed[row.skill_id] = {
                "id": row.skill_id, "name": row.display_name, "description": row.description or "",
            }

    try:
        from core.capabilities.skills.loader_factory import get_skill_loader

        for sid, meta in get_skill_loader().load_all_metadata().items():
            if sid not in listed and sid not in excluded:
                listed[sid] = {
                    "id": sid,
                    "name": getattr(meta, "name", sid),
                    "description": getattr(meta, "description", ""),
                }
    except Exception as exc:  # noqa: BLE001
        logger.debug("Failed to load skill metadata: %s", exc)
    return list(listed.values())


def _knowledge_spaces(db) -> List[Dict[str, Any]]:
    try:
        from core.harness.registry.catalog_options import catalog_options

        return catalog_options("kb_spaces", db)
    except Exception as fallback_error:  # noqa: BLE001
        from core.infra.failures import record_best_effort_failure

        record_best_effort_failure(
            "core.capabilities.agents.available_resources:list_available_resources", fallback_error
        )
        return []


def list_available_resources(self, owner_user_id: Optional[str] = None) -> Dict[str, Any]:
    """Resources an agent may bind; plugins are bound whole, never as loose skills or MCPs.

    The MCP list intentionally contains capabilities the user has personally
    switched off: a sub-agent binding is an explicit, narrower grant and may opt
    into one of them without turning it on for the user's main agent.
    Deployment-global MCPs disabled by an administrator remain unavailable.
    """
    plugins, plugin_skill_ids, plugin_mcp_ids = _plugins(self.db, owner_user_id)
    return {
        "mcp_servers": _mcp_servers(self.db, owner_user_id, plugin_mcp_ids),
        "skills": _skills(self.db, owner_user_id, plugin_skill_ids),
        "plugins": plugins,
        "kb_spaces": _knowledge_spaces(self.db),
        "ontology_tags": self._ontology_tag_options(),
    }
