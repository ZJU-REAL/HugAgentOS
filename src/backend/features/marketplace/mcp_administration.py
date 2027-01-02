from __future__ import annotations

from typing import Any, Dict, List, Optional

from core.capabilities.constants import KIND_MCP
from core.capabilities.mcp.cache_refresh import refresh_mcp_caches
from core.capabilities.mcp.connection import decrypt_mcp_headers, encrypt_mcp_headers
from core.foundation.db.models import AdminMcpServer
from core.foundation.infra.exceptions import BadRequestError
from core.foundation.infra.time import utc_now
from features.marketplace import (
    edition as ml,
    mcp_credentials,
    mcp_curated,
    mcp_listing,
    mcp_oauth_clients,
    mcp_validation,
    mcp_versions,
)
from features.marketplace.models import McpMarketInstallation
from sqlalchemy.orm import Session

# AdminMcpServer.extra_config key: this installation was already off when its item got suspended.
_OFF_BEFORE_SUSPENSION = "off_before_suspension"


def set_market_enabled(db: Session, slug: str, enabled: bool, *, updated_by: Optional[str] = None) -> Dict[str, Any]:
    mcp_versions.require_active_item(db, slug)
    return ml.set_listing_enabled(db, KIND_MCP, slug, enabled, updated_by=updated_by)


def _default_token_contract(credential_mode: Optional[str]):
    auth_schema = [{
        "key": "Authorization", "label": "Token / Authorization", "target": "header",
        "required": True, "secret": True, "prefix": "Bearer ",
    }]
    auth_config = mcp_validation.normalize_auth_config(
        {"default_method": "token", "methods": [{"id": "token", "type": "token", "label": "Token"}],
         "credential_mode": credential_mode or "installer"},
        auth_schema,
    )
    return auth_schema, auth_config


def update_market_item(
    db: Session, slug: str, *, display_name: Optional[str] = None, description: Optional[str] = None,
    user_intro: Optional[str] = None, category: Optional[str] = None, tags: Optional[List[str]] = None,
    icon: Optional[str] = None, requires_auth: Optional[bool] = None, credential_mode: Optional[str] = None,
    managed_credentials: Optional[Dict[str, str]] = None, oauth_registration: Optional[str] = None,
    oauth_client_id: Optional[str] = None, oauth_client_secret: Optional[str] = None,
    oauth_scopes: Optional[List[str]] = None, auth_type: Optional[str] = None,
    updated_by: Optional[str] = None,
) -> Dict[str, Any]:
    item = mcp_versions.require_active_item(db, slug)
    version = mcp_versions.version_for_item(db, item)
    from features.marketplace import managed_items

    if managed_items.managed_by(version) and any(
        v is not None for v in (display_name, description, requires_auth, credential_mode, managed_credentials,
                                oauth_registration, oauth_client_id, oauth_client_secret, oauth_scopes, auth_type)
    ):
        managed_items.refuse_admin_change(version, "修改名称、说明或认证方式")
    previous_auth_schema = list(version.auth_schema or [])

    if display_name is not None:
        normalized_name = display_name.strip()
        if not normalized_name:
            raise BadRequestError(message="MCP 市场名称不能为空")
        item.display_name = normalized_name
    if description is not None:
        item.description = description.strip()
    if user_intro is not None:
        item.user_intro = user_intro.strip() or None
    if category is not None:
        item.category = mcp_validation.validate_category(category)
    if tags is not None:
        item.tags = list(dict.fromkeys(str(t).strip() for t in tags if str(t).strip()))
    if icon is not None:
        item.icon = icon.strip() or None

    auth_schema = list(version.auth_schema or [])
    auth_config = mcp_validation.normalize_auth_config(version.auth_config, auth_schema)
    if auth_type == "oauth2" and credential_mode is not None:
        credential_mode = "installer"
    if requires_auth is False:
        auth_schema = []
        auth_config = mcp_validation.normalize_auth_config(
            {"default_method": "none", "methods": [{"id": "none", "type": "none", "label": "无需认证"}], "credential_mode": "installer"},
            auth_schema,
        )
    elif auth_type is not None and not any(m["type"] == auth_type for m in auth_config["methods"]):
        if version.approved_by == "system-curated":
            raise BadRequestError(message="精选模板的认证方式由模板定义，不能修改")
        if auth_type == "oauth2":
            auth_schema = []
            auth_config = mcp_validation.normalize_auth_config(
                {"default_method": "oauth2", "methods": [{"id": "oauth2", "type": "oauth2", "label": "OAuth 登录"}], "credential_mode": "installer"},
                auth_schema,
            )
        else:
            auth_schema, auth_config = _default_token_contract(credential_mode)
    elif requires_auth is True and not any(m["type"] != "none" for m in auth_config["methods"]):
        auth_schema, auth_config = _default_token_contract(credential_mode)

    if credential_mode is not None:
        if credential_mode not in {"installer", "admin"}:
            raise BadRequestError(message="MCP 凭据提供方式无效")
        if credential_mode == "admin" and not auth_schema:
            raise BadRequestError(message="请先勾选需要 Token/Auth")
        auth_config["credential_mode"] = credential_mode

    auth_config = mcp_oauth_clients.apply_oauth_policy(
        db, slug, auth_config, curated=version.approved_by == "system-curated",
        registration=oauth_registration, client_id=oauth_client_id,
        client_secret=oauth_client_secret, scopes=oauth_scopes, updated_by=updated_by,
    )
    auth_changed = (list(version.auth_schema or []), dict(version.auth_config or {})) != (auth_schema, auth_config)
    version.auth_schema, version.auth_config = auth_schema, auth_config
    if version.approved_by == "system-curated":
        mcp_curated.note_admin_edits(item, version, auth_changed=auth_changed)

    admin_source = mcp_credentials.admin_credential_source(db, item, version)
    if admin_source is not None:
        admin_source.extra_config = {**dict(admin_source.extra_config or {}), "market_auth_schema": auth_schema, "market_auth_config": auth_config}

    if auth_config["credential_mode"] == "admin":
        if item.source != "admin" or not version.source_server_id:
            raise BadRequestError(message="只有管理员发布的 MCP 才能统一配置 Token")
        if admin_source is None:
            raise BadRequestError(message="管理员发布源已不存在，无法统一配置 Token")
        source_headers = decrypt_mcp_headers(admin_source.headers)
        supplied = dict(managed_credentials or {})
        allowed_keys = {str(f.get("key") or "") for f in auth_schema}
        unknown_keys = sorted(k for k in supplied if k not in allowed_keys)
        if unknown_keys:
            raise BadRequestError(message=f"未知的 MCP 认证字段：{', '.join(unknown_keys)}")
        for field in auth_schema:
            value = str(supplied.get(str(field.get("key") or "").strip()) or "").strip()
            if value:
                source_headers[mcp_credentials.credential_storage_key(field)] = mcp_credentials.materialize_credential_value(field, value)
        admin_source.headers = encrypt_mcp_headers(source_headers)
        managed_headers = mcp_credentials.admin_managed_credential_headers(db, item, version, auth_method=str(auth_config["default_method"]))
        if not managed_headers:
            raise BadRequestError(message="请填写管理员统一 Token/Auth")
    else:
        managed_headers = {}

    item.updated_at = utc_now()
    inst_sids = [str(r[0]) for r in db.query(McpMarketInstallation.server_id).filter(McpMarketInstallation.slug == slug).all()]
    installations = db.query(AdminMcpServer).filter(AdminMcpServer.server_id.in_(inst_sids)).all() if inst_sids else []
    for server in installations:
        server.display_name, server.description, server.user_intro, server.icon, server.updated_at = (
            item.display_name, item.description or "", item.user_intro, item.icon, item.updated_at,
        )
        if requires_auth is False:
            hdrs = decrypt_mcp_headers(server.headers)
            for field in previous_auth_schema:
                hdrs.pop(mcp_credentials.credential_storage_key(field), None)
            server.headers = encrypt_mcp_headers(hdrs)
        elif managed_headers:
            hdrs = decrypt_mcp_headers(server.headers)
            hdrs.update(managed_headers)
            server.headers = encrypt_mcp_headers(hdrs)

    db.commit()
    refresh_mcp_caches()
    result = mcp_listing.get_market_item(db, slug, owner_user_id=None, viewer_user_id=None, admin=True)
    result["updated_installations"] = len(installations)
    return result


def delete_market_item(db: Session, slug: str, *, updated_by: Optional[str] = None) -> Dict[str, Any]:
    item = mcp_versions.require_active_item(db, slug)
    version = mcp_versions.version_for_item(db, item)
    from features.marketplace import managed_items

    managed_items.refuse_admin_change(version, "删除")
    if version.source_server_id:
        source = db.query(AdminMcpServer).filter(AdminMcpServer.server_id == version.source_server_id).first()
        if source and (source.extra_config or {}).get("market_source_only"):
            db.delete(source)
    item.deleted_at = item.updated_at = utc_now()
    db.commit()
    ml.set_listing_enabled(db, KIND_MCP, slug, False, updated_by=updated_by)
    return {"slug": slug, "deleted": True}


def set_suspended(db: Session, slug: str, *, suspended: bool, reason: str = "") -> Dict[str, Any]:
    item = mcp_versions.require_active_item(db, slug)
    from features.marketplace import managed_items

    managed_items.refuse_admin_change(mcp_versions.version_for_item(db, item), "停用或启用")
    item.status = "suspended" if suspended else "active"
    item.status_reason = (reason or "").strip() if suspended else None
    item.updated_at = utc_now()
    affected = suspend_installations(db, slug) if suspended else restore_installations(db, slug)
    db.commit()
    refresh_mcp_caches()
    return {
        "slug": slug, "status": item.status,
        "disabled_installations": affected if suspended else 0,
        "restored_installations": affected if not suspended else 0,
    }


def _installations(db: Session, slug: str, status: str):
    """The slug's installations in ``status``, each with its locked server row."""
    return (
        db.query(McpMarketInstallation, AdminMcpServer)
        .join(AdminMcpServer, AdminMcpServer.server_id == McpMarketInstallation.server_id)
        .filter(McpMarketInstallation.slug == slug, McpMarketInstallation.status == status)
        .populate_existing().with_for_update().all()
    )


def suspend_installations(db: Session, slug: str) -> int:
    """Switch the slug's installations off, remembering which were off already. The caller commits."""
    rows = _installations(db, slug, "active")
    for inst, server in rows:
        server.extra_config = {**(server.extra_config or {}), _OFF_BEFORE_SUSPENSION: not server.is_enabled}
        inst.status, inst.updated_at, server.is_enabled = "suspended", utc_now(), False
    return len(rows)


def restore_installations(db: Session, slug: str, *, unrecorded_off: bool = False) -> int:
    """Undo :func:`suspend_installations`; what its owner had switched off stays off. The caller commits.

    Suspensions made by earlier releases did not record that. An administrator's decision switches
    those on as it always did; the monitor passes ``unrecorded_off`` and leaves them to their owners.
    """
    restored = 0
    for inst, server in _installations(db, slug, "suspended"):
        config = dict(server.extra_config or {})
        was_off = config.pop(_OFF_BEFORE_SUSPENSION, unrecorded_off)
        inst.status, inst.updated_at = "active", utc_now()
        server.is_enabled, server.extra_config = not was_off, config
        restored += not was_off
    return restored
