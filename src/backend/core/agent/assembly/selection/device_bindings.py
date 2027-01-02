"""Assembly stage: turn the selected server keys into the configurations the run connects with."""

from __future__ import annotations

import asyncio
from dataclasses import replace

from core.agent.api_access.scope import scope_mcp_servers
from core.agent.assembly.capability_selection import CapabilitySelection, McpServers, merged
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope, logger
from core.agent.assembly.tools import mcp_config
from core.foundation.harness.registry.client_sessions import servers_for


async def device_bindings(
    request: AgentRequest, scope: AssemblyScope, selection: CapabilitySelection
) -> None:
    """Load the configuration of every selected server, with the headers of this run.

    Reads ``selection.servers.keys`` and what a desktop froze (``selection.device``). Writes
    the configurations and the servers behind the user's picks into ``selection.servers``;
    on a desktop also narrows the request's skills to those whose dependencies are met.
    """
    scope.log_step("capability snapshot prepared")
    servers = selection.servers
    await _load_configs(servers, scope)
    if selection.prepared is not None:
        await _bind_to_device(request, scope, selection)
    servers.prepared_configs = dict(servers.configs)
    if selection.device.plugins is not None and (plugins := selection.plugins) is not None:
        request.enabled_skill_ids = [
            s for s in selection.device.skill_ids or [] if s not in plugins.deferred_skill_ids
        ]
        servers.configs = {
            key: config
            for key, config in servers.configs.items()
            if key not in plugins.deferred_mcp_ids
        }
        servers.keys = list(servers.configs)

    # Explicit client tools are connection-owned, not persistent project capabilities.
    if scope.for_account and request.top_level_chat:
        servers.configs.update(
            servers_for(request.current_user_id, request.chat_id, request.run_id)
        )
        servers.keys = list(servers.configs)

    servers.configs = mcp_config.inject_runtime_headers(
        servers.configs,
        current_user_id=request.current_user_id,
        chat_id=request.chat_id,
        enabled_kb_ids=request.enabled_kb_ids,
        channel_origin=request.channel_origin,
        reranker_enabled=request.reranker_enabled,
    )
    if scope.api is not None:
        servers.configs = scope_mcp_servers(servers.configs, scope.api)
    if scope.evaluation is not None:
        servers.configs, servers.keys, request.enabled_skill_ids = {}, [], []


async def _load_configs(servers: McpServers, scope: AssemblyScope) -> None:
    """Load the configurations and find the servers behind what the user picked."""
    sources = dict(owned_servers=servers.owned, bridge_servers=servers.bridge)
    # A connector picked by the copy of a marketplace MCP that was not loaded
    # resolves to the copy that was. Both lookups read the server configuration
    # cache, which refreshes from the database.
    aliases, servers.configs = await asyncio.to_thread(
        lambda: (
            mcp_config.market_copy_aliases(servers.keys, **sources),
            mcp_config.filter_mcp_servers_by_keys(servers.keys, **sources),
        )
    )
    required = scope.required
    servers.connector_keys = mcp_config.required_mcp_server_keys(
        required.connector_ids, servers.keys, aliases
    )
    servers.plugin_keys = mcp_config.required_mcp_server_keys(
        required.plugin_mcp_ids, servers.keys, aliases
    )
    if required.connector_ids and not servers.connector_keys:
        scope.notice("所选连接器当前不可用或未获授权：" + ", ".join(required.connector_ids))
    if (
        required.plugin_id
        and required.plugin_mcp_ids
        and not servers.plugin_keys
        and not required.plugin_skill_ids
    ):
        scope.notice(f"所选插件「{required.plugin_name}」的连接器当前不可用。")


async def _bind_to_device(
    request: AgentRequest, scope: AssemblyScope, selection: CapabilitySelection
) -> None:
    """Bind the servers to what the desktop froze and drop skills whose dependencies are missing."""
    servers, device = selection.servers, selection.device
    servers.configs = await asyncio.to_thread(
        device.prepared.bind_mcp,
        servers.configs,
        servers.bridge_resolution[0] if servers.bridge_resolution else None,
    )
    prepared = await asyncio.to_thread(
        device.prepared.preflight,
        plugin_ids=merged(
            getattr(request.user_agent, "plugin_ids", None) or [],
            selection.sticky.plugin_ids,
            selection.mode.plugin_ids,
            [scope.required.plugin_id] if scope.required.plugin_id else [],
        ),
        available_mcp=set(servers.configs),
        available_kb=set(request.enabled_kb_ids or []),
    )
    scope.log_step("capability preflight completed")
    for name, reason in prepared.unavailable.items():
        scope.notice(f"能力「{name}」暂不可用（{reason}）。")
    skill_ids = device.skill_ids
    unusable = {
        str(row.get("skill_id"))
        for row in prepared.dependency_report.get("unavailable_skills") or []
    } | (set(skill_ids or []) - set(prepared.bindings))
    if unusable:
        logger.info("[factory] 本轮不提供依赖未满足的技能：%s", ", ".join(sorted(unusable)))
        skill_ids = [s for s in skill_ids or [] if s not in unusable]
        request.enabled_skill_ids = list(skill_ids)
    selection.device = replace(device, skill_ids=skill_ids, prepared=prepared)
