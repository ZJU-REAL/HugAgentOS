"""Browser OAuth install flow for remote MCP servers."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

from core.capabilities.constants import MCP_OAUTH_CLIENT_NAME
from core.capabilities.mcp import private_servers
from core.capabilities.mcp.cache_refresh import refresh_mcp_caches
from core.capabilities.mcp.connection import (
    materialize_mcp_http_connection,
    mcp_oauth_bundle_storage_key,
)
from core.capabilities.mcp.network import validate_remote_mcp_url
from core.capabilities.mcp.oauth import client_identity as oauth_client
from core.capabilities.mcp.oauth import token_storage as oauth_storage
from core.capabilities.mcp.probe import probe_mcp_connectivity
from core.foundation.config.settings import settings
from core.foundation.db.models import AdminMcpServer
from core.foundation.db.threads import run_db, run_in_session
from core.foundation.harness.registry.packages import marketplace_catalog
from core.foundation.infra.crypto import decrypt_secret, encrypt_secret
from core.foundation.infra.ephemeral import get_ephemeral_state
from core.foundation.infra.exceptions import BadRequestError, ResourceNotFoundError
from mcp.shared.auth import AuthorizationCodeResult, OAuthClientInformationFull, OAuthClientMetadata
from sqlalchemy.orm import Session

FLOW_TTL_SECONDS = 10 * 60
DISCOVERY_GRACE_SECONDS = 5.0


@dataclass
class OAuthInstallFlow:
    slug: str
    owner_user_id: Optional[str]
    installed_by: Optional[str]
    auth_method: str
    credentials: Dict[str, str]
    callback_url: str
    client_id: str = ""
    client_secret: str = ""
    flow_id: str = field(default_factory=lambda: f"mcpoauth_{uuid.uuid4().hex}")
    # Set for a user's self-service private MCP instead of a marketplace install.
    private_target: Optional[Dict[str, Any]] = None
    # Set when a user signs in to a plugin's connector (``plugin_sign_in.PluginGrantTarget``).
    grant_target: Any = None
    created_at: float = field(default_factory=time.time)
    status: str = "starting"
    authorization_url: str = ""
    error: str = ""
    result: Dict[str, Any] = field(default_factory=dict)
    callback_code: str = ""
    callback_state: Optional[str] = None
    callback_issuer: Optional[str] = None
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    callback_received: asyncio.Event = field(default_factory=asyncio.Event)


def flow_key(flow_id: str) -> str:
    return f"mcp:oauth:flow:{flow_id}"


def callback_key(flow_id: str) -> str:
    return f"mcp:oauth:callback:{flow_id}"


def state_key(state: str) -> str:
    # The redirect URI is fixed per deployment, so the callback finds its flow
    # through the SDK-generated ``state`` instead of a per-flow query string.
    return f"mcp:oauth:state:{state}"


async def _put_state(key: str, payload: Dict[str, Any]) -> None:
    await get_ephemeral_state().put(key, oauth_storage.compact_json(payload), ttl=FLOW_TTL_SECONDS)


async def store_flow_status(flow: OAuthInstallFlow) -> None:
    payload = {
        "flow_id": flow.flow_id,
        "slug": flow.slug,
        "owner_user_id": flow.owner_user_id,
        "status": flow.status,
        "authorization_url": flow.authorization_url,
        "error": flow.error,
        "result": dict(flow.result or {}),
    }
    await _put_state(flow_key(flow.flow_id), payload)


def _purge_expired_flows() -> None:
    cutoff = time.time() - FLOW_TTL_SECONDS
    flows = process_state().flows
    for flow_id, flow in list(flows.items()):
        if flow.created_at < cutoff:
            flows.pop(flow_id, None)


def _auth_methods(version) -> List[Dict[str, Any]]:
    return marketplace_catalog().normalize_auth_config(
        version.auth_config, list(version.auth_schema or [])
    )["methods"]


def _oauth_method(db: Session, slug: str, auth_method: str):
    _, version = marketplace_catalog().mcp_version(db, slug)
    method = next((row for row in _auth_methods(version) if row["id"] == auth_method), None)
    return method, marketplace_catalog().mcp_oauth_admin_client(db, slug) is not None


async def start_oauth_install(
    *,
    slug: str,
    owner_user_id: Optional[str],
    installed_by: Optional[str],
    auth_method: str,
    credentials: Dict[str, str],
    api_base: str,
    client_id: str = "",
    client_secret: str = "",
) -> Dict[str, str]:
    """Start a browser OAuth install and wait only until the authorize URL is known."""
    method, admin_app = await run_in_session(_oauth_method, slug, auth_method)
    if not method or method["type"] != "oauth2":
        raise BadRequestError(message="该 MCP 不支持所选 OAuth 认证方式")
    if admin_app:
        # The administrator's OAuth App is authoritative; never let an
        # installer substitute their own client for a managed listing.
        client_id = client_secret = ""
    if not admin_app and method.get("client_id_required") and not client_id.strip():
        raise BadRequestError(message="该 OAuth 服务需要 Client ID")
    if not admin_app and method.get("client_secret_required") and not client_secret.strip():
        raise BadRequestError(message="该 OAuth 服务需要 Client Secret")
    flow = OAuthInstallFlow(
        slug=slug,
        owner_user_id=owner_user_id,
        installed_by=installed_by,
        auth_method=auth_method,
        credentials=dict(credentials or {}),
        callback_url=oauth_client.callback_url(api_base),
        client_id=client_id.strip(),
        client_secret=client_secret.strip(),
    )
    return await launch(flow)


async def start_private_oauth(
    *,
    owner_user_id: str,
    target: Dict[str, Any],
    api_base: str,
    client_id: str = "",
    client_secret: str = "",
) -> Dict[str, str]:
    """Start consent for a user's own OAuth-protected MCP; it is saved once it connects."""
    flow = OAuthInstallFlow(
        slug="",
        owner_user_id=owner_user_id,
        installed_by=owner_user_id,
        auth_method="oauth2",
        credentials={},
        callback_url=oauth_client.callback_url(api_base),
        client_id=client_id.strip(),
        client_secret=client_secret.strip(),
        private_target=dict(target),
    )
    return await launch(flow)


async def launch(flow: OAuthInstallFlow) -> Dict[str, str]:
    """Run the flow in the background and hand back once the authorize URL is known."""
    _purge_expired_flows()
    process_state().flows[flow.flow_id] = flow
    await store_flow_status(flow)
    asyncio.create_task(run_flow(flow), name=f"mcp-oauth-{flow.flow_id}")
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(flow.ready.wait(), timeout=DISCOVERY_GRACE_SECONDS)
    if flow.status == "failed":
        raise BadRequestError(message=flow.error or "无法启动 OAuth 登录")
    return {
        "flow_id": flow.flow_id,
        "authorization_url": flow.authorization_url,
        "status": flow.status,
    }


def probe_candidate(
    *,
    display_name: str,
    description: Optional[str],
    transport: str,
    url: Optional[str],
    headers: Dict[str, str],
    extra_config: Dict[str, Any],
) -> AdminMcpServer:
    """A transient, disabled row that only carries the connection being authorized."""
    return AdminMcpServer(
        server_id=f"oauth_probe_{uuid.uuid4().hex[:16]}",
        display_name=display_name,
        description=description or "",
        transport=transport,
        url=url,
        headers=headers,
        args=[],
        env_vars={},
        env_inherit=[],
        is_enabled=False,
        extra_config=extra_config,
    )


@dataclass(frozen=True)
class FlowInputs:
    """What a flow authorizes: the server to connect to and how to register with it."""

    candidate: AdminMcpServer
    runtime_url: str
    allow_private_network: bool
    scopes: List[str]
    client_registration: str = "auto"
    # The administrator's own OAuth App, which an installer cannot replace.
    admin_client: Optional[tuple[str, str]] = None


def _market_inputs(db: Session, flow: OAuthInstallFlow) -> FlowInputs:
    """What the OAuth probe needs from the market listing, read in one session."""
    item, version = marketplace_catalog().mcp_version(db, flow.slug)
    method = next(row for row in _auth_methods(version) if row["id"] == flow.auth_method)
    headers = marketplace_catalog().installation_secrets(
        version,
        flow.credentials,
        {},
        auth_method=flow.auth_method,
    )
    candidate = probe_candidate(
        display_name=item.display_name,
        description=item.description,
        transport=version.transport,
        url=version.url,
        headers=headers,
        extra_config={},
    )
    runtime_url, _ = materialize_mcp_http_connection(version.url, headers)
    policy = marketplace_catalog().mcp_oauth_install_policy(db, flow.slug, runtime_url)
    return FlowInputs(
        candidate,
        runtime_url,
        bool(policy["allow_private_network"]),
        list(method.get("scopes") or []),
        str(method.get("client_registration") or "auto"),
        policy["admin_client"],
    )


def _private_inputs(flow: OAuthInstallFlow) -> FlowInputs:
    """Inputs for a self-service MCP: the user's own endpoint, no marketplace policy."""
    target = flow.private_target or {}
    headers = dict(target.get("headers") or {})
    candidate = private_servers.build_private_server(
        owner_user_id=str(flow.owner_user_id),
        display_name=str(target.get("display_name") or ""),
        description=str(target.get("description") or ""),
        user_intro=target.get("user_intro"),
        transport=str(target.get("transport") or "streamable_http"),
        url=str(target.get("url") or ""),
        headers=headers,
        icon=target.get("icon"),
    )
    runtime_url, _ = materialize_mcp_http_connection(candidate.url, headers)
    # A user-supplied endpoint never inherits the admin-published network allowance.
    allow_private_network = bool(settings.server.mcp_self_service_allow_private_network)
    return FlowInputs(
        candidate, runtime_url, allow_private_network, list(target.get("scopes") or [])
    )


async def _inputs(flow: OAuthInstallFlow) -> FlowInputs:
    if flow.grant_target is not None:
        return await run_in_session(flow.grant_target.inputs)
    if flow.private_target is not None:
        return _private_inputs(flow)
    return await run_in_session(_market_inputs, flow)


async def _bundle_storage(
    flow: OAuthInstallFlow, inputs: FlowInputs
) -> oauth_storage.OAuthBundleStorage:
    """The token bundle this flow fills in, with the client it registers as."""
    # Recorded so a later marketplace submission knows whether installers
    # can register automatically or must bring their own OAuth App.
    if inputs.admin_client is not None:
        registration = "admin_app"
    else:
        registration = "manual" if flow.client_id else inputs.client_registration
    local = urlparse(flow.callback_url).hostname in {"localhost", "127.0.0.1", "::1"}
    metadata = OAuthClientMetadata(
        application_type="native" if local else "web",
        redirect_uris=[flow.callback_url],
        token_endpoint_auth_method="client_secret_post" if flow.client_secret else "none",
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        scope=" ".join(inputs.scopes) or None,
        client_name=MCP_OAUTH_CLIENT_NAME,
    ).model_dump(mode="json", exclude_none=True)
    storage = oauth_storage.OAuthBundleStorage(
        {
            "server_url": inputs.runtime_url,
            "client_metadata": metadata,
            # Refreshes run later from the stored bundle; they must keep the
            # network boundary this install was admitted under.
            "allow_private_network": inputs.allow_private_network,
            "client_registration": registration,
            "client_secret_supplied": bool(flow.client_secret),
        }
    )
    if flow.client_id:
        await storage.set_client_info(
            OAuthClientInformationFull(
                **metadata,
                client_id=flow.client_id,
                client_secret=flow.client_secret or None,
            )
        )
    return storage


async def _publish_authorize_url(flow: OAuthInstallFlow, url: str) -> None:
    """SDK redirect handler: hand the URL to the browser that polls this flow."""
    state = (parse_qs(urlparse(url).query).get("state") or [""])[0]
    if state:
        await get_ephemeral_state().put(state_key(state), flow.flow_id, ttl=FLOW_TTL_SECONDS)
    flow.authorization_url = url
    flow.status = "waiting_for_user"
    await store_flow_status(flow)
    flow.ready.set()


async def _wait_for_callback(flow: OAuthInstallFlow) -> AuthorizationCodeResult:
    """SDK callback handler: the browser may return to this process or to another one."""
    deadline = time.monotonic() + 300.0
    while time.monotonic() < deadline:
        if flow.callback_received.is_set():
            if flow.error:
                raise RuntimeError(flow.error)
            return AuthorizationCodeResult(
                code=flow.callback_code or "", state=flow.callback_state, iss=flow.callback_issuer
            )
        raw = await get_ephemeral_state().get(callback_key(flow.flow_id))
        if raw:
            payload = json.loads(raw)
            if callback_error := str(payload.get("error") or ""):
                raise RuntimeError(callback_error)
            encrypted_code = str(payload.get("code") or "")
            code = decrypt_secret(encrypted_code) if encrypted_code else ""
            return AuthorizationCodeResult(
                code=code or "", state=payload.get("state"), iss=payload.get("iss")
            )
        await asyncio.sleep(0.5)
    raise TimeoutError("OAuth 登录回调超时")


async def _raise_if_cancelled(flow: OAuthInstallFlow) -> None:
    if flow.error:
        raise RuntimeError(flow.error)
    persisted = await get_ephemeral_state().get(flow_key(flow.flow_id))
    status = json.loads(persisted) if persisted else {}
    if status.get("status") == "failed":
        raise RuntimeError(str(status.get("error") or "OAuth 登录已取消"))


async def _save(
    flow: OAuthInstallFlow, candidate: AdminMcpServer, bundle: Dict[str, Any]
) -> Dict[str, Any]:
    if flow.grant_target is not None:
        result = await run_in_session(flow.grant_target.save, bundle, candidate.tools_json)
        await run_db(refresh_mcp_caches)
        return result
    if flow.private_target is not None:
        headers = dict(flow.private_target.get("headers") or {})
        headers[mcp_oauth_bundle_storage_key()] = oauth_storage.compact_json(bundle)
        return await private_servers.save_private_server(candidate, headers)
    return await marketplace_catalog().install_market_item(
        flow.slug,
        owner_user_id=flow.owner_user_id,
        installed_by=flow.installed_by,
        credentials=flow.credentials,
        auth_method=flow.auth_method,
        oauth_bundle=bundle,
    )


async def _authorize(flow: OAuthInstallFlow, inputs: FlowInputs) -> Dict[str, Any]:
    """Connect as the user, through the browser consent, and return the granted bundle."""
    if inputs.admin_client is not None:
        flow.client_id, flow.client_secret = inputs.admin_client
    storage = await _bundle_storage(flow, inputs)
    # Only offered when no client is pinned; the SDK still falls back
    # to DCR when the authorization server does not advertise CIMD.
    offer_cimd = inputs.client_registration == "auto" and not flow.client_id
    provider = oauth_storage.build_oauth_provider(
        inputs.runtime_url,
        storage.bundle,
        storage=storage,
        redirect_handler=functools.partial(_publish_authorize_url, flow),
        callback_handler=functools.partial(_wait_for_callback, flow),
        client_metadata_url=oauth_client.client_metadata_url() if offer_cimd else None,
        allow_private_network=inputs.allow_private_network,
    )
    ok, error = await probe_mcp_connectivity(
        inputs.candidate,
        validate=True,
        oauth_provider=provider,
        timeout_seconds=300.0,
    )
    if not ok:
        raise RuntimeError(f"OAuth MCP 连接失败：{error}")
    await _raise_if_cancelled(flow)
    return storage.capture_context(provider)


async def run_flow(flow: OAuthInstallFlow) -> None:
    """Drive one OAuth install; it may wait minutes for the user and holds no session."""
    try:
        inputs = await _inputs(flow)
        await validate_remote_mcp_url(
            inputs.runtime_url,
            allow_private_network=inputs.allow_private_network,
            require_https=False,
        )
        bundle = await _authorize(flow, inputs)
        flow.status = "installing"
        await store_flow_status(flow)
        flow.result = await _save(flow, inputs.candidate, bundle)
        flow.status = "completed"
        await store_flow_status(flow)
    except BaseException as exc:  # noqa: BLE001
        flow.status = "failed"
        flow.error = str(exc)
        await store_flow_status(flow)
    finally:
        flow.ready.set()


async def resolve_callback_flow(flow_id: Optional[str], state: Optional[str]) -> str:
    """Flow for a browser callback: legacy ``flow_id`` query, else the ``state`` mapping."""
    if flow_id:
        return flow_id
    mapped = await get_ephemeral_state().get(state_key(state)) if state else None
    if not mapped:
        raise ResourceNotFoundError("mcp_oauth_flow", state or "")
    return str(mapped)


async def complete_callback(
    flow_id: str,
    *,
    code: str = "",
    state: Optional[str] = None,
    iss: Optional[str] = None,
    error: str = "",
) -> None:
    flow = process_state().flows.get(flow_id)
    public_raw = await get_ephemeral_state().get(flow_key(flow_id))
    if not flow and not public_raw:
        raise ResourceNotFoundError("mcp_oauth_flow", flow_id)
    await _put_state(
        callback_key(flow_id),
        {
            "code": encrypt_secret(code) if code else "",
            "state": state,
            "iss": iss,
            "error": error,
        },
    )
    status = "failed" if error else "processing_callback"
    if flow:
        flow.callback_code = code
        flow.callback_state = state
        flow.callback_issuer = iss
        flow.error = error
        flow.status = status
        flow.callback_received.set()
        await store_flow_status(flow)
    else:
        payload = json.loads(public_raw)
        payload["status"] = status
        payload["error"] = error
        await _put_state(flow_key(flow_id), payload)


async def cancel_flow(flow_id: str, *, owner_user_id: Optional[str]) -> Dict[str, Any]:
    """Idempotently stop an OAuth flow owned by the current installer."""
    status = await get_flow_status(flow_id, owner_user_id=owner_user_id)
    if status["status"] in {"completed", "failed"}:
        return status
    await complete_callback(flow_id, error="OAuth 登录已取消")
    return await get_flow_status(flow_id, owner_user_id=owner_user_id)


async def get_flow_status(flow_id: str, *, owner_user_id: Optional[str]) -> Dict[str, Any]:
    raw = await get_ephemeral_state().get(flow_key(flow_id))
    if not raw:
        raise ResourceNotFoundError("mcp_oauth_flow", flow_id)
    payload = json.loads(raw)
    if payload.get("owner_user_id") != owner_user_id:
        raise ResourceNotFoundError("mcp_oauth_flow", flow_id)
    return {
        "flow_id": flow_id,
        "status": str(payload.get("status") or "starting"),
        "authorization_url": str(payload.get("authorization_url") or ""),
        "error": str(payload.get("error") or ""),
        "result": dict(payload.get("result") or {}),
    }


@dataclass
class OauthState:
    flows: Dict[str, OAuthInstallFlow] = field(default_factory=dict)


_STATE = OauthState()


def process_state() -> OauthState:
    return _STATE
