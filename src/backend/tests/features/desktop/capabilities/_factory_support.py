"""Agent factory inputs reduced to what a capability test chooses itself."""

from __future__ import annotations

from types import SimpleNamespace

import core.capabilities.catalog.switches as catalog
from core.agent.assembly.selection import capabilities as factory_capabilities
from core.agent.assembly.tools import mcp_config as factory_mcp_config
from core.capabilities.mcp.configured_servers import McpServerConfigService
from core.capabilities.skills.loading import loader_factory
from features.desktop.bridge import gateway as bridge_gateway


def stub_factory_inputs(monkeypatch, *, skills=(), mcp_servers=None) -> None:
    """Leave prepare/preflight real; ``skills`` is read again for every agent built."""
    servers = mcp_servers or {}
    no_servers = SimpleNamespace(
        get_all_servers=lambda **kw: {}, get_owned_servers=lambda *a, **kw: {}
    )
    no_skills = SimpleNamespace(get_skill_dir=lambda sid: None)
    monkeypatch.setattr(
        "core.workspace.sandbox.permissions.approval.resolve_approval_mode", lambda *a, **kw: "auto"
    )
    monkeypatch.setattr(catalog, "get_enabled_ids", lambda *a: [])
    monkeypatch.setattr(
        factory_capabilities, "effective_main_available_skills", lambda: list(skills)
    )
    monkeypatch.setattr(factory_capabilities, "filter_skill_ids_for_user", lambda ids, uid: ids)
    monkeypatch.setattr(factory_capabilities, "mcp_ids_bound_to_skills", lambda *a: [])
    monkeypatch.setattr(loader_factory, "get_skill_loader", lambda: no_skills)
    monkeypatch.setattr(McpServerConfigService, "get_instance", classmethod(lambda cls: no_servers))
    monkeypatch.setattr(bridge_gateway, "cloud_gateway_mcp_configs", lambda *a, **kw: {})
    monkeypatch.setattr(
        factory_mcp_config, "effective_mcp_server_keys", lambda *a, **kw: list(servers)
    )
    monkeypatch.setattr(
        factory_mcp_config, "filter_mcp_servers_by_keys", lambda *a, **kw: dict(servers)
    )
