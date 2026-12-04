"""Browser OAuth sign-in for the remote connectors of an installed plugin."""
from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import httpx2
from core.capabilities.mcp import oauth, oauth_client, user_grants
from core.capabilities.mcp.management import (
    McpHostResolutionError,
    decrypt_mcp_headers,
    materialize_mcp_http_connection,
    refresh_mcp_caches,
    validate_remote_mcp_url,
)
from core.capabilities.plugins.packaging.sources import component_keys
from core.config.settings import settings
from core.db.models import AdminMcpServer, InstalledPlugin
from core.infra.exceptions import BadRequestError, ResourceNotFoundError
from sqlalchemy.orm import Session

# Slow but working services answer in up to ten seconds; the page shows progress meanwhile.
_PROBE_TIMEOUT_S = 20.0


def _plugin_servers(db: Session, install_id: str, user_id: str) -> List[AdminMcpServer]:
    """Third-party remote connectors of a plugin this user can see."""
    from core.config.mcp_config import mcp_http_url
    from extensions.mcp_servers._ports import PORTS

    plugin = db.query(InstalledPlugin).filter(InstalledPlugin.install_id == install_id).first()
    if plugin is None or plugin.owner_user_id not in (None, user_id):
        raise ResourceNotFoundError("installed_plugin", install_id)
    server_ids = component_keys(plugin.component_ids or {}, "mcp")
    rows = (
        db.query(AdminMcpServer)
        .filter(
            AdminMcpServer.server_id.in_(server_ids),
            AdminMcpServer.transport.in_(("streamable_http", "sse")),
        )
        .order_by(AdminMcpServer.server_id)
        .all()
    )
    from core.capabilities.mcp.service import rewrite_builtin_mcp_host

    bundled = {mcp_http_url(server_id) for server_id in PORTS}
    return [
        row for row in rows
        if row.url
        and rewrite_builtin_mcp_host(row.url) not in bundled
        # A global connector the administrator turned off is not usable by anyone.
        and (row.owner_user_id is not None or row.is_enabled)
    ]


def _server(db: Session, install_id: str, server_id: str, user_id: str) -> AdminMcpServer:
    for row in _plugin_servers(db, install_id, user_id):
        if row.server_id == server_id:
            return row
    raise ResourceNotFoundError("plugin_mcp", server_id)


def _allow_private_network(row: AdminMcpServer) -> bool:
    """Administrator-installed endpoints may be intranet; a user's own follow the switch."""
    return row.owner_user_id is None or settings.server.mcp_self_service_allow_private_network


@dataclass
class PluginGrantTarget:
    """What one sign-in is for; ``oauth.run_flow`` reads it before and after consent."""

    install_id: str
    server_id: str
    user_id: str
    scopes: List[str] = field(default_factory=list)

    def inputs(self, db: Session):
        row = _server(db, self.install_id, self.server_id, self.user_id)
        headers = decrypt_mcp_headers(row.headers)
        candidate = AdminMcpServer(
            server_id=f"oauth_probe_{uuid.uuid4().hex[:16]}",
            display_name=row.display_name,
            description=row.description or "",
            transport=row.transport,
            url=row.url,
            headers=headers,
            args=[],
            env_vars={},
            env_inherit=[],
            is_enabled=False,
            extra_config=dict(row.extra_config or {}),
        )
        runtime_url, _ = materialize_mcp_http_connection(row.url or "", headers)
        method = {"client_registration": "auto", "scopes": self.scopes}
        policy = {"admin_client": None, "allow_private_network": _allow_private_network(row)}
        return method, candidate, runtime_url, policy

    def save(self, db: Session, bundle: Dict[str, Any], tools: Optional[list]) -> Dict[str, Any]:
        if not bundle.get("tokens"):
            raise BadRequestError(message="该连接器没有要求登录，可以直接使用")
        row = _server(db, self.install_id, self.server_id, self.user_id)
        user_grants.save(db, server_id=row.server_id, user_id=self.user_id, bundle=bundle)
        captured = any(isinstance(t, dict) and t.get("inputSchema") for t in row.tools_json or [])
        # A shared row takes a listing only while it has none, so one user's account
        # does not keep rewriting what everybody else sees.
        if tools and (row.owner_user_id is not None or not captured):
            row.tools_json = tools
        db.commit()
        return {"server_id": row.server_id, "action": "authorized"}


async def start(
    target: PluginGrantTarget, *, api_base: str, client_id: str = "", client_secret: str = ""
) -> Dict[str, str]:
    from core.db.threads import run_in_session

    # Reject a connector that is not the user's before any outbound request.
    await run_in_session(lambda db: _server(db, target.install_id, target.server_id, target.user_id) and None)
    oauth.purge_expired_flows()
    return await oauth.launch(
        oauth.OAuthInstallFlow(
            flow_id=f"mcpoauth_{uuid.uuid4().hex}",
            slug="",
            owner_user_id=target.user_id,
            installed_by=target.user_id,
            auth_method="oauth2",
            credentials={},
            callback_url=oauth_client.callback_url(api_base),
            client_id=client_id.strip(),
            client_secret=client_secret.strip(),
            grant_target=target,
        )
    )


def revoke(db: Session, install_id: str, server_id: str, user_id: str) -> None:
    row = _server(db, install_id, server_id, user_id)
    user_grants.forget(db, [row.server_id], user_id=user_id)
    db.commit()
    refresh_mcp_caches()


def _status_inputs(db: Session, install_id: str, user_id: str) -> List[Dict[str, Any]]:
    rows = _plugin_servers(db, install_id, user_id)
    granted = user_grants.granted_ids(db, [row.server_id for row in rows], user_id)
    result = []
    for row in rows:
        url, headers = materialize_mcp_http_connection(row.url or "", decrypt_mcp_headers(row.headers))
        result.append({
            "server_id": row.server_id,
            "name": row.display_name or row.server_id,
            "authorized": row.server_id in granted,
            "url": url,
            "headers": headers,
            "sse": row.transport == "sse",
            "allow_private_network": _allow_private_network(row),
        })
    return result


async def _asks_for_login(server: Dict[str, Any]) -> Optional[bool]:
    """Plugin manifests rarely declare OAuth, so ask the server: it answers 401.

    None means it did not answer, which must not read as "no login needed".
    """
    try:
        await validate_remote_mcp_url(
            server["url"], allow_private_network=server["allow_private_network"], require_https=False
        )
        headers = {**server["headers"], "Accept": "application/json, text/event-stream"}
        body = None if server["sse"] else {"jsonrpc": "2.0", "id": 0, "method": "ping"}
        async with httpx2.AsyncClient(timeout=_PROBE_TIMEOUT_S, follow_redirects=False) as client:
            # Streamed, because an open SSE response never ends.
            async with client.stream(
                "GET" if server["sse"] else "POST", server["url"], headers=headers, json=body
            ) as response:
                return response.status_code == 401
    except McpHostResolutionError:
        return None
    except BadRequestError:  # an address this deployment never calls on a user's behalf
        return False
    except Exception:  # noqa: BLE001 - timeout or connection failure
        return None


async def authorization_status(install_id: str, user_id: str) -> List[Dict[str, Any]]:
    """The plugin's connectors that need a login, and whether this user has signed in."""
    from core.db.threads import run_in_session

    servers = await run_in_session(_status_inputs, install_id, user_id)

    async def needs_login(server: Dict[str, Any]) -> Optional[bool]:
        return True if server["authorized"] else await _asks_for_login(server)

    needed = await asyncio.gather(*(needs_login(server) for server in servers))
    return [
        {**{key: server[key] for key in ("server_id", "name", "authorized")}, "reachable": asks is not None}
        for server, asks in zip(servers, needed) if asks is not False
    ]
