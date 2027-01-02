"""Assembly stage: decide which MCP servers the run connects to."""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from core.agent.assembly.capability_selection import CapabilitySelection, McpServers
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope
from core.agent.assembly.tools import mcp_config
from core.capabilities.mcp.configured_servers import McpServerConfigService
from core.foundation.harness.registry import device_catalog
from core.foundation.harness.registry.run_capabilities import has_run_capabilities


def _owned_servers(user_id: str, *, enabled_only: bool) -> dict[str, Any]:
    """The MCPs the user added for themself, read from the database."""
    try:
        return McpServerConfigService.get_instance().get_owned_servers(
            user_id, enabled_only=enabled_only
        )
    except Exception:
        return {}


def _bridge_servers(mcp_ids: Optional[list[str]]) -> tuple[dict[str, Any], list[Any], dict]:
    """The cloud MCPs a desktop reaches, how their names resolved, why others are unavailable.

    双端桌面本机后端：云端授权 MCP 以「指向云端能力网关的 HTTP MCP」形态
    作为独立配置源进入装配，最终仍受 enabled_mcp_ids allowlist 收口。
    云端部署 / 纯本机模式下桥未激活，此处为空。
    """
    resolution, unavailable = [], {}
    try:
        servers = device_catalog.cloud_gateway_mcp_configs(
            mcp_ids, resolution_out=resolution, unavailable_out=unavailable
        )
    except Exception:  # noqa: BLE001
        if has_run_capabilities():
            raise  # a desktop binding failure must not fall back to another source
        servers = {}
    return servers, resolution, unavailable


async def server_selection(
    request: AgentRequest, scope: AssemblyScope, selection: CapabilitySelection
) -> None:
    """Resolve the enabled ids to the servers that exist for this user.

    Reads the global, private and desktop-bridged server lists. Writes ``selection.servers``
    (keys and sources, no configuration yet); drops unavailable ids from the request.
    """
    required, sticky = scope.required, selection.sticky
    # A sub-agent's binding is explicit and may opt into one of the owner's
    # personally disabled MCPs without enabling it for the main agent. The
    # explicit enabled_mcp_ids list below remains the final allowlist, so
    # unrelated private MCPs are not loaded.
    owned_enabled_only = not (
        request.project_environment is not None
        or request.user_agent is not None
        or selection.skill_mcp_ids
        or required.connector_ids
        or required.plugin_mcp_ids
        or sticky.direct_mcp_ids
        or sticky.plugin_mcp_ids
    )
    # Both sources read the database (the owned rows also resolve the model
    # env overlay), so they run in worker threads, side by side.
    reads = [asyncio.to_thread(_bridge_servers, request.enabled_mcp_ids)]
    if request.current_user_id and scope.evaluation is None:
        user_id = str(request.current_user_id)
        reads.append(asyncio.to_thread(_owned_servers, user_id, enabled_only=owned_enabled_only))
    (bridge, resolution, unavailable), *owned = await asyncio.gather(*reads)
    servers = McpServers(
        owned=owned[0] if owned else {}, bridge=bridge, bridge_resolution=resolution
    )
    if scope.api is not None and servers.bridge:
        raise ValueError("API 模式不能借用个人桌面能力网关，请使用已发布的服务端 MCP")
    for server_id, reason in unavailable.items():
        scope.notice(f"连接器「{server_id}」暂不可用（{reason}）。")
    if request.enabled_mcp_ids is not None:
        request.enabled_mcp_ids = [m for m in request.enabled_mcp_ids if m not in unavailable]

    # Determine which MCP servers to connect. The catalog and the server
    # configuration cache it reads refresh from the database.
    servers.keys = await asyncio.to_thread(
        mcp_config.effective_mcp_server_keys,
        enabled_mcp_ids=request.enabled_mcp_ids,
        owned_servers=servers.owned,
        bridge_servers=servers.bridge,
    )
    selection.servers = servers
    scope.log_step("capability selection resolved")
