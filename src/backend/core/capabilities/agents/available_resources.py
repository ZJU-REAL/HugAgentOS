"""List the MCP servers, skills, plugins and knowledge spaces an agent may bind."""
from __future__ import annotations
from typing import Any, Dict, List, Optional
import logging
from sqlalchemy import or_

logger = logging.getLogger(__name__)


def _visible_to(model, owner_user_id: Optional[str]):
    """Shared rows, plus the owner's private ones."""
    if not owner_user_id:
        return model.owner_user_id.is_(None)
    return or_(model.owner_user_id.is_(None), model.owner_user_id == owner_user_id)


def list_available_resources(self, owner_user_id: Optional[str] = None) -> Dict[str, Any]:
    """Resources an agent may bind; plugins are bound whole, never as loose skills or MCPs.

    The MCP list intentionally contains capabilities the user has personally
    switched off: a sub-agent binding is an explicit, narrower grant and may opt
    into one of them without turning it on for the user's main agent.
    Deployment-global MCPs disabled by an administrator remain unavailable.
    """
    from core.db.models import AdminMcpServer, InstalledPlugin

    try:
        plugin_rows = (
            self.db.query(InstalledPlugin)
            .filter(_visible_to(InstalledPlugin, owner_user_id))
            .order_by(InstalledPlugin.created_at.desc())
            .all()
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Failed to list installed plugins: %s", exc)
        plugin_rows = []

    plugin_skill_ids: set = set()
    plugin_mcp_ids: set = set()
    # A plugin may exist both globally (install_id=slug@global) and privately
    # (slug@<uid>). List one per slug, preferring the private version: its
    # components carry the user's fingerprint and match their sandbox credentials.
    # plugin_skill_ids / plugin_mcp_ids still accumulate from **all** rows, so the
    # loose lists exclude both versions' components.
    _plugin_by_slug: Dict[str, Dict[str, Any]] = {}
    for p in plugin_rows:
        cids = p.component_ids or {}
        s_ids = list(cids.get("skills") or [])
        m_ids = list(cids.get("mcp") or [])
        plugin_skill_ids.update(s_ids)
        plugin_mcp_ids.update(m_ids)
        slug = (p.install_id or "").rsplit("@", 1)[0]
        is_owned = bool(owner_user_id) and p.owner_user_id == owner_user_id
        existing = _plugin_by_slug.get(slug)
        if existing is None or (is_owned and not existing["_owned"]):
            _plugin_by_slug[slug] = {
                "id": p.install_id,
                "name": p.name,
                "description": p.description or "",
                "skill_count": len(s_ids),
                "mcp_count": len(m_ids),
                "_owned": is_owned,
            }
    plugin_list: List[Dict[str, Any]] = [
        {k: v for k, v in item.items() if k != "_owned"} for item in _plugin_by_slug.values()
    ]

    # Built-in plugin MCPs can also be present in the static catalog without
    # a source_plugin DB row.  They still belong under the plugin selector,
    # not the loose MCP selector.
    try:
        from core.capabilities.plugins.management import builtin_plugin_component_ids

        _, builtin_plugin_mcp_ids = builtin_plugin_component_ids()
        plugin_mcp_ids.update(builtin_plugin_mcp_ids)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Failed to load built-in plugin MCP ids: %s", exc)

    # Whether each MCP is already enabled for the main agent. Display metadata only;
    # disabled options remain bindable here.
    enabled_mcp_ids: Optional[set[str]] = None
    if owner_user_id:
        try:
            from core.capabilities.catalog.resolver import resolve_all_runtime_enabled

            _skills, _agents, resolved_mcps = resolve_all_runtime_enabled(
                self.db, owner_user_id
            )
            if resolved_mcps is not None:
                enabled_mcp_ids = set(resolved_mcps)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to resolve user MCP enablement: %s", exc)

    mcp_servers = (
        self.db.query(AdminMcpServer)
        .filter(
            # Other users' private rows (their copies of the same plugins) must not leak in.
            _visible_to(AdminMcpServer, owner_user_id),
            # Unlike plugin_mcp_ids alone, this also excludes orphaned plugin rows.
            AdminMcpServer.source_plugin.is_(None),
        )
        .order_by(AdminMcpServer.sort_order)
        .all()
    )
    mcp_list: List[Dict[str, Any]] = []
    seen_mcp_ids: set = set()
    for server in mcp_servers:
        # A global false is an administrator lock.  A private false is the
        # owner's personal off state and remains eligible for an explicit
        # sub-agent binding.
        if server.owner_user_id is None and not server.is_enabled:
            continue
        if server.server_id in plugin_mcp_ids:
            continue
        mcp_list.append(
            {
                "id": server.server_id,
                "name": server.display_name,
                "description": server.description,
                "enabled": (
                    server.server_id in enabled_mcp_ids
                    if enabled_mcp_ids is not None
                    else bool(server.is_enabled)
                ),
            }
        )
        seen_mcp_ids.add(server.server_id)

    # Some built-in MCP entries are catalog-defined and do not
    # necessarily have a same-named AdminMcpServer row.  Include every
    # administrator-enabled catalog item so the selector is complete.
    try:
        from core.capabilities.catalog.runtime import get_runtime_catalog

        runtime_catalog = get_runtime_catalog(self.db, include_runtime_details=False)
        for item in runtime_catalog.get("mcp") or []:
            item_id = str(item.get("id") or "").strip()
            if (
                not item_id
                or item_id in seen_mcp_ids
                or item_id in plugin_mcp_ids
                or not bool(item.get("enabled", True))
            ):
                continue
            mcp_list.append(
                {
                    "id": item_id,
                    "name": item.get("name") or item_id,
                    "description": item.get("description") or item.get("desc") or "",
                    "enabled": (
                        item_id in enabled_mcp_ids
                        if enabled_mcp_ids is not None
                        else bool(item.get("enabled", True))
                    ),
                }
            )
            seen_mcp_ids.add(item_id)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Failed to load catalog MCP resources: %s", exc)

    # The filesystem loader sees **every** materialized skill, including other users'
    # private skills and those their plugins installed, which plugin_skill_ids (plugins
    # visible to this user) misses. Exclude both kinds from AdminSkill directly.
    from core.db.models import AdminSkill

    excluded_skill_ids = set(plugin_skill_ids)
    try:
        for row in self.db.query(
            AdminSkill.skill_id, AdminSkill.source_plugin, AdminSkill.owner_user_id
        ).all():
            if row.source_plugin or (row.owner_user_id and row.owner_user_id != owner_user_id):
                excluded_skill_ids.add(row.skill_id)
    except Exception as exc:
        logger.debug("Failed to precompute skill exclusion sets: %s", exc)

    skill_list: List[Dict[str, Any]] = []
    try:
        db_skills = (
            self.db.query(AdminSkill)
            .filter(
                AdminSkill.is_enabled == True,
                _visible_to(AdminSkill, owner_user_id),
            )
            .order_by(AdminSkill.updated_at.desc())
            .all()
        )
        seen_ids = set()
        for s in db_skills:
            if s.skill_id in excluded_skill_ids:
                continue
            skill_list.append(
                {"id": s.skill_id, "name": s.display_name, "description": s.description or ""}
            )
            seen_ids.add(s.skill_id)
    except Exception:
        seen_ids = set()

    try:
        from core.capabilities.skills.loader_factory import get_skill_loader

        loader = get_skill_loader()
        for sid, meta in loader.load_all_metadata().items():
            if sid not in seen_ids and sid not in excluded_skill_ids:
                skill_list.append(
                    {
                        "id": sid,
                        "name": getattr(meta, "name", sid),
                        "description": getattr(meta, "description", ""),
                    }
                )
    except Exception as exc:
        logger.debug("Failed to load filesystem skills: %s", exc)

    kb_list: List[Dict[str, Any]] = []
    try:
        from core.harness.registry.catalog_options import catalog_options
        kb_list = catalog_options("kb_spaces", self.db)
    except Exception as fallback_error:
        from core.infra.failures import record_best_effort_failure
        record_best_effort_failure('core.capabilities.agents.available_resources:list_available_resources', fallback_error)

    return {
        "mcp_servers": mcp_list,
        "skills": skill_list,
        "plugins": plugin_list,
        "kb_spaces": kb_list,
        "ontology_tags": self._ontology_tag_options(),
    }
