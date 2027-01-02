from __future__ import annotations

import uuid
from typing import Any, Dict, Optional

from core.capabilities.constants import KIND_MCP
from core.capabilities.mcp.tool_metadata import tool_snapshot_hash
from core.capabilities.mcp.cache_refresh import refresh_mcp_caches
from core.capabilities.mcp.probe import probe_mcp_connectivity
from core.capabilities.mcp.network import validate_remote_mcp_url
from core.capabilities.mcp.connection import decrypt_mcp_headers, encrypt_mcp_headers, materialize_mcp_http_connection
from core.foundation.db.models import AdminMcpServer
from core.foundation.db.threads import run_db, run_in_session
from core.foundation.infra.exceptions import BadRequestError, ResourceNotFoundError
from core.foundation.infra.time import utc_now
from features.marketplace import edition as ml, mcp_copies, mcp_credentials, mcp_validation, mcp_versions
from features.marketplace.models import McpMarketInstallation, McpMarketItem, McpMarketVersion
from sqlalchemy.orm import Session

_CANDIDATE_COPY_FIELDS = (
    "display_name", "description", "user_intro", "transport", "command", "args", "url",
    "env_vars", "env_inherit", "is_enabled", "sort_order", "extra_config", "tools_json",
    "icon", "owner_user_id", "source_plugin", "created_by", "updated_at",
)


def _require_installable(db: Session, slug: str, owner_user_id: Optional[str]) -> McpMarketItem:
    """The listing, when this owner may install it right now."""
    item = mcp_versions.require_installable_item(db, slug)
    if owner_user_id is not None:
        if slug in ml.get_disabled_ids(db, KIND_MCP):
            raise ResourceNotFoundError("mcp_market_item", slug)
        ml.ensure_item_visible(db, KIND_MCP, slug, owner_user_id, resource="mcp_market_item")
    return item


def _plan_installation(
    db: Session, slug: str, owner_user_id: Optional[str], installed_by: Optional[str],
    credentials: Optional[Dict[str, str]], auth_method: Optional[str], oauth_bundle: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    item = _require_installable(db, slug, owner_user_id)
    version = mcp_versions.version_for_item(db, item)
    auth_config = mcp_validation.normalize_auth_config(version.auth_config, list(version.auth_schema or []))
    selected_method = str(auth_method or auth_config["default_method"])
    selected = next((m for m in auth_config["methods"] if m["id"] == selected_method), None)
    if selected is None:
        raise BadRequestError(message="不支持所选 MCP 认证方式")
    if selected["type"] == "oauth2" and not oauth_bundle:
        raise BadRequestError(message="请先完成 OAuth 登录")
    if selected["type"] != "oauth2" and oauth_bundle:
        raise BadRequestError(message="当前认证方式不能写入 OAuth 凭据")

    existing_q = db.query(McpMarketInstallation).filter(McpMarketInstallation.slug == slug)
    existing = (
        existing_q.filter(McpMarketInstallation.owner_user_id.is_(None))
        if owner_user_id is None else existing_q.filter(McpMarketInstallation.owner_user_id == owner_user_id)
    ).first()
    existing_server = (
        db.query(AdminMcpServer).filter(AdminMcpServer.server_id == existing.server_id).first() if existing else None
    )
    if existing_server is None and owner_user_id is None and version.source_server_id:
        src = db.query(AdminMcpServer).filter(
            AdminMcpServer.server_id == version.source_server_id, AdminMcpServer.owner_user_id.is_(None),
        ).first()
        if src and (src.extra_config or {}).get("market_source_only"):
            existing_server = src

    old_headers = decrypt_mcp_headers(existing_server.headers) if existing_server else {}
    managed_headers = mcp_credentials.admin_managed_credential_headers(db, item, version, auth_method=selected_method)
    headers = mcp_credentials.installation_secrets(
        version, dict(credentials or {}), {**managed_headers, **old_headers},
        auth_method=selected_method, oauth_bundle=oauth_bundle,
    )
    copy_source = None
    if owner_user_id is not None:
        copy_source = mcp_copies.credential_source(db, item, version, auth_method=selected_method, headers=headers)
        if copy_source != "installer" and slug in mcp_copies.system_server_ids(db):
            raise BadRequestError(message=f"「{item.display_name}」已由系统统一提供，无需重复安装")

    runtime_url, _ = materialize_mcp_http_connection(version.url, headers)
    now = utc_now()
    base_extra = (
        {k: v for k, v in dict(existing_server.extra_config or {}).items() if k not in {"market_source_only", "market_source_slug"}}
        if existing_server else {}
    )
    candidate = AdminMcpServer(
        server_id=existing_server.server_id if existing_server else f"mmcp_{uuid.uuid4().hex[:20]}",
        display_name=item.display_name, description=item.description or "", user_intro=item.user_intro,
        transport=version.transport, command=None, args=[], url=version.url, env_vars={}, env_inherit=[],
        headers=headers, is_enabled=True, sort_order=0,
        extra_config={
            **base_extra, "market_slug": slug, "market_item": slug, "market_version": version.version,
            "listing_notice": dict(version.listing_notice or {}), "auth_method": selected_method,
            **({"credential_source": copy_source} if copy_source else {}),
        },
        tools_json=list(version.tools_json or []), icon=item.icon, owner_user_id=owner_user_id,
        source_plugin=None, created_by=installed_by,
        created_at=existing_server.created_at if existing_server else now, updated_at=now,
    )
    return {
        "candidate": candidate, "headers": headers, "runtime_url": runtime_url,
        "allow_private_network": (
            mcp_validation.installs_admin_published_endpoint(item, version, runtime_url)
            or mcp_validation.self_service_private_network_allowed()
        ),
        "item_id": item.slug, "version_id": version.version_id,
        "install_id": existing.install_id if existing else None,
        "existing_server_id": existing_server.server_id if existing_server else None, "now": now,
    }


async def install_market_item(
    slug: str, *, owner_user_id: Optional[str], installed_by: Optional[str],
    credentials: Optional[Dict[str, str]] = None, auth_method: Optional[str] = None,
    oauth_bundle: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Install a marketplace MCP: plan, probe the live server, then commit."""
    from features.marketplace import managed_items

    managed = await run_in_session(managed_items.try_install, slug, owner_user_id, installed_by)
    if managed is not None:
        await run_db(refresh_mcp_caches)
        return managed
    plan = await run_in_session(_plan_installation, slug, owner_user_id, installed_by, credentials, auth_method, oauth_bundle)
    await validate_remote_mcp_url(plan["runtime_url"], allow_private_network=plan["allow_private_network"], require_https=False)
    ok, error = await probe_mcp_connectivity(plan["candidate"], validate=True)
    if not ok:
        raise BadRequestError(message=f"MCP 安装检测失败：{error}")
    result = await run_in_session(_commit_installation, slug, owner_user_id, installed_by, plan)
    await run_db(refresh_mcp_caches)
    return result


def _commit_installation(
    db: Session, slug: str, owner_user_id: Optional[str], installed_by: Optional[str], plan: Dict[str, Any],
) -> Dict[str, Any]:
    candidate, headers, now = plan["candidate"], plan["headers"], plan["now"]
    # The probe took up to a minute: an administrator may have suspended, unlisted
    # or deleted the item meanwhile.
    item = _require_installable(db, plan["item_id"], owner_user_id)
    version = db.get(McpMarketVersion, plan["version_id"])
    existing = db.get(McpMarketInstallation, plan["install_id"]) if plan["install_id"] else None
    existing_server = (
        db.query(AdminMcpServer).filter(AdminMcpServer.server_id == plan["existing_server_id"]).first()
        if plan["existing_server_id"] else None
    )
    discovery_mode = str((version.listing_notice or {}).get("discovery_mode") or "reviewed")
    if discovery_mode == "per_install":
        candidate.extra_config = {**dict(candidate.extra_config or {}), "discovery_mode": discovery_mode}
    elif tool_snapshot_hash(candidate.tools_json or []) != version.tool_hash:
        item.status, item.status_reason, item.updated_at = "changed", "远程工具或参数结构已变化，等待管理员重新审核", now
        db.commit()
        raise BadRequestError(message="远程 MCP 工具清单已发生变化，已暂停安装并等待重新审核")

    server = existing_server or AdminMcpServer(server_id=candidate.server_id)
    for field in _CANDIDATE_COPY_FIELDS:
        setattr(server, field, getattr(candidate, field))
    server.headers = encrypt_mcp_headers(headers)
    if not existing_server:
        server.created_at = now
        db.add(server)
        db.flush()
    if existing:
        action = "updated" if existing.version_id != version.version_id else "existing"
        existing.version_id, existing.status, existing.installed_by, existing.updated_at = (
            version.version_id, "active", installed_by, now,
        )
    else:
        existing = McpMarketInstallation(
            install_id=f"mcpins_{uuid.uuid4().hex}", slug=slug, version_id=version.version_id,
            server_id=server.server_id, owner_user_id=owner_user_id, status="active",
            installed_by=installed_by, created_at=now, updated_at=now,
        )
        db.add(existing)
        action = "installed"
    db.commit()
    result: Dict[str, Any] = {
        "install_id": existing.install_id, "server_id": server.server_id,
        "slug": slug, "version": version.version, "action": action,
    }
    if owner_user_id is None:
        copies = mcp_copies.reconcile_market_copies(db, slug).get(slug)
        if copies:
            result["private_copies"] = copies
    return result
