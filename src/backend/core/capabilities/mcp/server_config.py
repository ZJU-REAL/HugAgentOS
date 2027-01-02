"""Turn a stored MCP server row into the configuration its client connects with."""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict
from urllib.parse import urlparse, urlunparse

from core.capabilities.mcp.connection import (
    decrypt_mcp_headers,
    materialize_mcp_http_connection,
    mcp_oauth_bundle_storage_key,
)
from core.capabilities.mcp.oauth.token_storage import OAuthBundleStorage, build_oauth_provider
from core.foundation.config.settings import settings
from core.foundation.config.store.system_config import SystemConfigService
from core.foundation.db.models import AdminMcpServer
from core.foundation.infra.failures import record_best_effort_failure
from core.models.mcp_env import mcp_env_overlay
from extensions.mcp_servers._ports import deployed_port

logger = logging.getLogger(__name__)


def rewrite_builtin_mcp_host(url: str) -> str:
    """Point built-in http://mcp:<port>/mcp URLs at settings.server.mcp_host and local port namespace."""
    if not url or ("//mcp:" not in url and "//mcp/" not in url):
        return url
    try:
        parts = urlparse(url)
        if parts.hostname != "mcp":
            return url
        host = settings.server.mcp_host
        netloc = f"{host}:{deployed_port(parts.port)}" if parts.port else host
        path = "/mcp" if parts.path == "/mcp/" else parts.path
        return urlunparse(parts._replace(netloc=netloc, path=path))
    except Exception:
        return url


def _environment(row: AdminMcpServer) -> Dict[str, str]:
    env = {k: v for k in (row.env_inherit or []) if (v := os.getenv(k)) is not None}
    env.update({k: v for k, v in (row.env_vars or {}).items() if isinstance(v, str)})
    for overlay in (
        mcp_env_overlay,
        lambda: SystemConfigService.get_instance().get_service_env_overlay(),
    ):
        try:
            env.update(overlay() or {})
        except Exception as exc:
            record_best_effort_failure("core.capabilities.mcp.server_config:_environment", exc)
    return env


def server_config(row: AdminMcpServer) -> dict:
    """The runtime configuration of a server row, its secrets decrypted."""
    cfg: Dict[str, Any] = {
        "transport": row.transport,
        "source_plugin": row.source_plugin,
        "owner_user_id": row.owner_user_id,
        "display_name": row.display_name or row.server_id,
        "description": row.description or "",
    }
    if row.transport == "stdio":
        cfg["command"] = row.command or "python"
        cfg["args"] = list(row.args or [])

    if row.transport in ("streamable_http", "sse"):
        plaintext_headers = decrypt_mcp_headers(row.headers)
        runtime_url, runtime_headers = materialize_mcp_http_connection(
            row.url or "", plaintext_headers
        )
        cfg["url"] = rewrite_builtin_mcp_host(runtime_url)
        if runtime_headers:
            cfg["headers"] = runtime_headers
        if oauth_raw := plaintext_headers.get(mcp_oauth_bundle_storage_key()):
            try:
                oauth_bundle = json.loads(oauth_raw)
                cfg["oauth_provider"] = build_oauth_provider(
                    cfg["url"],
                    oauth_bundle,
                    storage=OAuthBundleStorage(oauth_bundle, server_id=row.server_id),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("Invalid OAuth bundle for MCP '%s': %s", row.server_id, exc)

    if env := _environment(row):
        cfg["env"] = env

    extra = row.extra_config if isinstance(row.extra_config, dict) else {}
    for key in ("market_item", "credential_source"):
        if extra.get(key):
            cfg[key] = extra[key]
    for key in ("execution_timeout", "transport_timeout", "permission_default"):
        if extra.get(key) is not None:
            cfg[key] = extra[key]
    if isinstance(extra.get("tool_permissions"), dict):
        cfg["tool_permissions"] = dict(extra["tool_permissions"])
    return cfg
