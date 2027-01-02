"""MCP server configuration for HugAgentOS.

Registry-managed process servers use streamable HTTP in the dedicated MCP
container or desktop launcher. Embedded desktop gateways are registered separately.

Server IDs are also keys in ``core/foundation/config/display_names.py`` and consumed by
``core/capabilities/catalog/loader.py``; renaming requires updating those.
"""

from __future__ import annotations

from typing import Dict
from urllib.parse import urlsplit

from core.foundation.config import local_mode
from core.foundation.config import settings as app_config
from extensions.mcp_servers import registry
from extensions.mcp_servers._ports import PORTS as _PORTS


def _this_plane() -> str:
    return "local" if local_mode.local_mode_enabled() else "cloud"


def mcp_http_url(server_id: str) -> str:
    return f"http://{app_config.settings.server.mcp_host}:{_PORTS[server_id]}/mcp"


def builtin_mcp_configs(location=None) -> Dict[str, dict]:
    """Discover only process MCPs installed on this execution plane."""
    location = location or _this_plane()
    return {
        server.server_id: {
            "transport": "streamable_http",
            "url": mcp_http_url(server.server_id),
            "env": {},
        }
        for server in registry.process_servers(location)
        if server.catalog
    }


MCP_SERVERS = builtin_mcp_configs()


def builtin_available_on_this_plane(server_id: str) -> bool:
    """Placement constrains registered built-ins; third-party MCPs remain independent."""
    server = registry.SERVERS.get(server_id)
    if server is None:
        return True
    return server.exposure == "process" and server.installed_on(_this_plane())


def builtin_launcher_serves_this_plane() -> bool:
    """内置 MCP 是否由本执行面自己承载。

    容器部署由专用 mcp 容器承载；本机单模式由本进程拉起的 launcher 承载；桌面双模式
    （桥接密钥已注入）工具全部来自云端 manifest，本机不运行任何内置 MCP。
    """
    if not app_config.settings.deploy.is_local:
        return True
    from core.foundation.harness.registry.host_runtime import requires_remote_execution

    return not requires_remote_execution()


def launcher_backed(url: str) -> bool:
    """该 HTTP 地址是否指向本机 launcher 的端口段（loopback + `_ports` 登记的端口）。"""
    try:
        parsed = urlsplit(str(url or ""))
    except ValueError:
        return False
    if parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        return False
    try:
        return parsed.port in set(_PORTS.values())
    except ValueError:
        return False
