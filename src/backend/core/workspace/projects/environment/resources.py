"""Authorized capability inventory for project environments."""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from core.foundation.auth.accounts.users import UserService
from core.foundation.db.models import AdminMcpServer, AdminSkill, InstalledPlugin
from core.foundation.harness.registry import device_catalog
from core.workspace.projects.constants import ENVIRONMENT_FIELDS
from sqlalchemy import or_


def _keys(entries):
    return [
        (
            str(
                e.get("id")
                or e.get("key")
                or e.get("skill_id")
                or e.get("server_id")
                or e.get("agent_id")
            )
            if isinstance(e, dict)
            else str(e)
        )
        for e in entries or []
    ]


class _Inventory:
    """What one account may use, by kind: ``{field: {id: item}}``, each item with the
    dependencies it brings."""

    def __init__(self) -> None:
        self.graph: dict[str, dict[str, dict]] = {field: {} for field in ENVIRONMENT_FIELDS}

    def put(
        self, field: str, ident: str, name: str, description: str, **dependencies: Iterable[str]
    ) -> None:
        self.graph[field][ident] = {
            "id": ident,
            "name": name,
            "description": description,
            "dependencies": dependencies,
        }

    def add(self, field: str, item: Mapping[str, Any]) -> None:
        """An item that is listed without dependencies, unless the kind already has it."""
        self.graph[field].setdefault(item["id"], {**item, "dependencies": {}})

    def keep(self, field: str, allowed: Iterable[str]) -> None:
        allowed = set(allowed)
        items = self.graph[field].items()
        self.graph[field] = {ident: item for ident, item in items if ident in allowed}


def _switched_off(row: Any) -> bool:
    """A global row that the administrator disabled."""
    return row.owner_user_id is None and not row.is_enabled


def _add_agents(inventory: _Inventory, db, user_id: str, service) -> None:
    from core.capabilities.agents.builtin import merge_builtin_subagents

    agents = merge_builtin_subagents(
        service.list_for_user(user_id),
        disabled_agent_ids=UserService(db).get_disabled_builtin_subagent_ids(user_id),
        include_disabled=True,
    )
    agents = device_catalog.merge_items(agents, device_catalog.agent_entries(), key="agent_id")
    for agent in agents:
        if agent.get("is_enabled", True):
            inventory.put(
                "agent_ids",
                agent["agent_id"],
                agent["name"],
                agent.get("description", ""),
                skill_ids=agent.get("skill_ids", []),
                mcp_ids=agent.get("mcp_server_ids", []),
                plugin_ids=agent.get("plugin_ids", []),
            )


def _add_skills(inventory: _Inventory, db, user_id: str, available: list[dict]) -> None:
    from core.capabilities.skills.loading.loader_factory import get_skill_loader

    # Only the grant columns: skill rows also carry their content.
    rows = {
        row.skill_id: row
        for row in db.query(AdminSkill.skill_id, AdminSkill.owner_user_id, AdminSkill.is_enabled)
    }
    for skill_id, meta in get_skill_loader().load_all_metadata().items():
        row = rows.get(skill_id)
        if row and (row.owner_user_id not in (None, user_id) or _switched_off(row)):
            continue
        inventory.put(
            "skill_ids",
            skill_id,
            getattr(meta, "name", skill_id),
            getattr(meta, "description", ""),
            mcp_ids=list(getattr(meta, "mcp_server_ids", []) or []),
        )
    for item in available:
        row = rows.get(item["id"])
        if not (row and _switched_off(row)):
            inventory.add("skill_ids", item)


def _add_mcp_servers(inventory: _Inventory, db, user_id: str, available: list[dict]) -> None:
    server = AdminMcpServer
    rows = db.query(
        server.server_id,
        server.owner_user_id,
        server.is_enabled,
        server.display_name,
        server.description,
    ).filter(or_(server.owner_user_id == user_id, server.owner_user_id.is_(None)))
    for row in rows.all():
        if not _switched_off(row):
            name = row.display_name or row.server_id
            inventory.put("mcp_ids", row.server_id, name, row.description or "")
    for item in available:
        inventory.add("mcp_ids", item)


def _add_plugins(inventory: _Inventory, db, user_id: str) -> None:
    from core.capabilities.plugins.management import list_installed

    callable_ids = {
        plugin["install_id"]
        for plugin in list_installed(db, user_id, include_global=True)
        if plugin["callable"]
    }
    plugin = InstalledPlugin
    rows = db.query(
        plugin.install_id, plugin.name, plugin.description, plugin.component_ids
    ).filter(or_(plugin.owner_user_id == user_id, plugin.owner_user_id.is_(None)))
    for row in rows.all():
        if row.install_id not in callable_ids:
            continue
        parts = row.component_ids or {}
        inventory.put(
            "plugin_ids",
            row.install_id,
            row.name,
            row.description or "",
            skill_ids=_keys(parts.get("skills")),
            mcp_ids=_keys(parts.get("mcp")),
            agent_ids=_keys(parts.get("agents")),
            plugin_ids=_keys(parts.get("plugins")),
        )


def _add_device_capabilities(inventory: _Inventory, user_id: str) -> None:
    """Desktop projections use the same authorized account inventory as runtime."""
    from core.capabilities.constants import KIND_PLUGIN

    overlay = device_catalog.catalog_overlay(user_id)
    for field, entries in (("skill_ids", overlay["skills"]), ("mcp_ids", overlay["mcp"])):
        for entry in entries:
            inventory.add(field, entry)

    installed = device_catalog.installations(KIND_PLUGIN, user_id=user_id)
    plugins = inventory.graph["plugin_ids"]
    for entry in device_catalog.plugin_entries(user_id):
        ident = entry["install_id"]
        inventory.put(
            "plugin_ids",
            ident,
            entry["name"],
            entry["description"],
            skill_ids=_keys(entry["skills"]),
            mcp_ids=_keys(entry["mcp"]),
        )
        # The picker uses the cloud installation identity; desktop activation
        # uses the account/profile-qualified installation identity. Keep both
        # in the authorized closure without duplicating picker entries.
        for local in installed:
            if local.install_id == ident or local.payload.get("cloud_install_id") != ident:
                continue
            plugins[ident]["dependencies"].setdefault("plugin_ids", []).append(local.install_id)
            plugins[local.install_id] = {
                "id": local.install_id,
                "name": entry["name"],
                "selectable": False,
                "dependencies": {},
            }
        # Component inventory is authorized by the plugin projection. Runtime
        # preparation still verifies file readiness and account authorization.
        for field, parts in (("skill_ids", entry["skills"]), ("mcp_ids", entry["mcp"])):
            for component in _keys(parts):
                inventory.add(field, {"id": component, "name": component})


def _keep_authorized(inventory: _Inventory, db, user_id: str) -> None:
    """Use the same authoritative ownership, suspension and readiness gate as explicit chat
    invocation; listing a resource is not a permission grant."""
    from core.capabilities.catalog.resolver import resolve_explicit_runtime_capabilities

    skills, servers, _, _ = resolve_explicit_runtime_capabilities(
        db,
        user_id,
        skill_ids=list(inventory.graph["skill_ids"]),
        mcp_ids=list(inventory.graph["mcp_ids"]),
    )
    inventory.keep("skill_ids", skills)
    inventory.keep("mcp_ids", servers)


def environment_resources(db, user_id: str) -> dict[str, dict[str, dict]]:
    """Everything a project of this user may be limited to, by environment field and id."""
    from core.capabilities.agents.edition import UserAgentService

    service = UserAgentService(db)
    available = service.list_available_resources(owner_user_id=user_id)
    inventory = _Inventory()
    _add_agents(inventory, db, user_id, service)
    _add_skills(inventory, db, user_id, available["skills"])
    _add_mcp_servers(inventory, db, user_id, available["mcp_servers"])
    _add_plugins(inventory, db, user_id)
    _add_device_capabilities(inventory, user_id)
    _keep_authorized(inventory, db, user_id)
    return inventory.graph
