"""Plugin user-facing API — browse the plugin marketplace + install from it + import Claude Code / Codex plugins.

GET    /v1/plugins                          plugin marketplace list (flags whether already installed)
GET    /v1/plugins/installed                my installed plugins
GET    /v1/plugins/installed/{id}/detail    installed plugin detail (incl. skill/MCP components and their details)
GET    /v1/plugins/feishu-cli/app/status    Feishu shared-app initialization status
POST   /v1/plugins/feishu-cli/app/init      start Feishu shared-app initialization
POST   /v1/plugins/feishu-cli/app/reset     reset Feishu shared-app initialization
GET    /v1/plugins/{slug}                   marketplace plugin detail (component manifest + required secrets + dropped preview)
POST   /v1/plugins/{slug}/install           install from the plugin marketplace (private, owner = current user)
POST   /v1/plugins/import                   upload a .zip to import an external plugin (native/CC/Codex)
DELETE /v1/plugins/installed/{id}           uninstall
GET    /v1/plugins/installed/{id}/mcp-auth  connectors that need a login, and whether I signed in
POST   /v1/plugins/installed/{id}/mcp/{server_id}/oauth/start  sign in to one connector (browser OAuth)
DELETE /v1/plugins/installed/{id}/mcp/{server_id}/oauth        sign out of it
PATCH  /v1/plugins/installed/{id}/enable    overall on/off switch
PATCH  /v1/plugins/installed/{id}/meta      edit my imported plugin's display metadata (name/category/icon)

Permissions: browsing/viewing details is open to all logged-in users; **installing from the
marketplace requires ``can_install_market_plugin`` and importing a zip requires
``can_import_plugin``** (same split as skills: ``can_install_market_skill`` / ``can_add_skill``;
granted per user, team or role in the Config backend, off by default). Uninstalling your own
plugin needs neither. Admin global install goes through ``admin_plugins``. Installed/imported components
automatically appear in the "mine" section of ``/v1/catalog`` and are registered to the agent
(owned private items, effective once is_enabled=True).

The Feishu shared-app initialization endpoints require ``require_system_settings`` so CE instance
admins can use them without exposing the instance-wide app setup to ordinary users.
"""

from __future__ import annotations
from features.marketplace import plugin_market

import json
import logging
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from api.deps import require_system_settings
from core.auth.backend import UserContext, get_current_user
from core.auth.capabilities import can_manage_owned, require_capability, resolve_user_capabilities
from core.capabilities.mcp import oauth_client, plugin_oauth
from core.db.engine import get_db
from core.infra.exceptions import AccessDeniedError, BadRequestError, ResourceNotFoundError
from core.infra.responses import created_response, success_response
from features.marketplace import edition as ml
from core.capabilities.plugins import management as ps
from core.harness.registry.run_capabilities import has_run_capabilities
from core.capabilities.constants import KIND_PLUGIN

router = APIRouter(prefix="/v1/plugins", tags=["Plugin"])
logger = logging.getLogger(__name__)


def _parse_secrets(secrets: Optional[str]) -> Dict[str, str]:
    """Parse the secrets JSON string from the multipart form into a dict (400 if invalid)."""
    if not secrets:
        return {}
    try:
        parsed = json.loads(secrets)
    except (TypeError, ValueError):
        raise BadRequestError(message="secrets 必须是合法 JSON 对象")
    return {str(k): str(v) for k, v in parsed.items()} if isinstance(parsed, dict) else {}


def _require_can_import_plugin(user_id: str, db: Session) -> None:
    """Plugin package import permission: personal explicit -> role -> team default -> off by default."""
    require_capability(db, user_id, "can_import_plugin", "管理员未开放导入插件包功能")


def _require_can_install_market_plugin(user_id: str, db: Session) -> None:
    require_capability(db, user_id, "can_install_market_plugin", "管理员未开放从插件市场安装功能")


def _require_plugin_manage(user_id: str, db: Session) -> None:
    """Managing a plugin you already have (e.g. accepting its upgrade): either plugin bit is enough."""
    if not can_manage_owned(resolve_user_capabilities(db, user_id), "plugin"):
        raise AccessDeniedError(message="管理员未开放插件安装/导入功能", reason="plugin_manage_disabled")


@router.get("", summary="内置插件包列表")
def list_plugins(
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    items = plugin_market.list_plugins(db, owner_user_id=str(user.user_id))
    return success_response(data={"items": items})


@router.get("/installed", summary="我已安装的插件")
def list_installed(
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from features.desktop.capabilities import device_catalog

    items = ps.list_installed(db, owner_user_id=str(user.user_id), include_global=True)
    # 云端账号装的插件登记在本机登记表里、业务库没有行，要投影进来才看得到。按 slug
    # 合并：install_id 两边天生对不上（见 merge_items_by_id），云端那份的信息为准。
    items = device_catalog.merge_items(
        items, device_catalog.plugin_entries(user_id=str(user.user_id)), key="slug"
    )
    return success_response(data={"items": items})


@router.get("/installed/{install_id}/detail", summary="已安装插件详情（含组件）")
def get_installed_detail(
    install_id: str,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """已安装插件的完整详情：技能（含指令/文件清单）+ MCP（含工具列表）。"""
    # 云端同步来的插件在本机业务库里查不到，走登记表那份，否则详情页直接 404。
    from features.desktop.capabilities import device_catalog

    projected = device_catalog.plugin_detail(install_id, user_id=str(user.user_id), db=db)
    if projected is not None:
        return success_response(data=projected)
    return success_response(
        data=ps.get_installed_detail(db, install_id, owner_user_id=str(user.user_id))
    )


@router.get("/installed/{install_id}/mcp-auth", summary="插件连接器的登录状态")
async def get_mcp_authorization(install_id: str, user: UserContext = Depends(get_current_user)):
    items = await plugin_oauth.authorization_status(install_id, str(user.user_id))
    return success_response(data={"items": items})


class StartMcpOAuthRequest(BaseModel):
    scopes: List[str] = Field(default_factory=list, max_length=50)
    client_id: str = Field("", max_length=512)
    client_secret: str = Field("", max_length=2000)


@router.post("/installed/{install_id}/mcp/{server_id}/oauth/start", summary="登录插件连接器")
async def start_mcp_oauth(
    install_id: str,
    server_id: str,
    body: StartMcpOAuthRequest,
    request: Request,
    user: UserContext = Depends(get_current_user),
):
    """Poll ``/v1/mcp-market/oauth/status/{flow_id}`` like a marketplace install."""
    target = plugin_oauth.PluginGrantTarget(
        install_id, server_id, str(user.user_id), [s.strip() for s in body.scopes if s.strip()]
    )
    return success_response(
        data=await plugin_oauth.start(
            target,
            api_base=oauth_client.public_api_base(request),
            client_id=body.client_id,
            client_secret=body.client_secret,
        )
    )


@router.delete("/installed/{install_id}/mcp/{server_id}/oauth", summary="退出插件连接器的登录")
def revoke_mcp_oauth(
    install_id: str,
    server_id: str,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    plugin_oauth.revoke(db, install_id, server_id, str(user.user_id))
    return success_response(data={"server_id": server_id, "authorized": False})


@router.get("/feishu-cli/app/status", summary="查询飞书插件共享应用初始化状态")
async def get_feishu_app_status(_: str = Depends(require_system_settings)):
    """Expose the existing one-click Lark app setup from the plugin page.

    CE does not ship the Config console, so the system-settings capability is
    the shared authorization seam for both CE instance admins and EE admins.
    """
    from integrations.lark.service import LarkService

    return success_response(data=LarkService().app_status())


@router.post("/feishu-cli/app/init", summary="从飞书插件页发起共享应用初始化")
async def init_feishu_app(_: str = Depends(require_system_settings)):
    from integrations.lark.service import LarkService

    return success_response(data=await LarkService().start_app_init())


@router.post("/feishu-cli/app/reset", summary="从飞书插件页重置共享应用")
async def reset_feishu_app(_: str = Depends(require_system_settings)):
    from integrations.lark.service import LarkService

    return success_response(data=await LarkService().reset_app())


@router.get("/{slug}", summary="内置插件详情")
def get_plugin(
    slug: str,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ml.ensure_item_visible(db, KIND_PLUGIN, slug, str(user.user_id), resource="plugin")
    return success_response(data=ps.get_plugin_detail(slug, db))


class InstallRequest(BaseModel):
    secrets: Dict[str, str] = Field(
        default_factory=dict, description="凭据键值（按 required_secrets 提供）"
    )


@router.post("/{slug}/install", status_code=201, summary="从插件市场安装（私有）")
def install_plugin(
    slug: str,
    body: InstallRequest = InstallRequest(),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    # Admin global install goes through admin_plugins.
    if has_run_capabilities():
        from features.desktop.local.market_install import install_plugin as install_local

        return created_response(data=install_local(db, str(user.user_id), slug, body.secrets))
    _require_can_install_market_plugin(str(user.user_id), db)
    ml.ensure_item_visible(db, KIND_PLUGIN, slug, str(user.user_id), resource="plugin")
    result = ps.install_plugin(
        db,
        slug,
        owner_user_id=str(user.user_id),
        secrets=body.secrets,
        created_by=str(user.user_id),
    )
    return created_response(data=result)


@router.post("/import", status_code=201, summary="导入外部插件（上传 zip）")
def import_plugin(
    file: UploadFile = File(..., description="插件包 .zip（native / Claude Code / Codex）"),
    secrets: Optional[str] = Form(None, description="凭据 JSON 字符串"),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """上传插件 zip 并导入（私有）。返回 import_report（imported / adapted / dropped）。"""
    if has_run_capabilities():
        from features.desktop.local.skills.editor import install_archive

        if _parse_secrets(secrets):
            raise BadRequestError(message="本机插件凭据请通过连接配置设置，不写入插件包")
        return created_response(
            data=install_archive(str(user.user_id), file.file.read(), "plugin")
        )
    _require_can_import_plugin(str(user.user_id), db)
    raw = file.file.read()
    secret_map = _parse_secrets(secrets)
    result = ps.import_plugin_from_zip(
        db,
        raw,
        owner_user_id=str(user.user_id),
        secrets=secret_map,
        created_by=str(user.user_id),
    )
    return created_response(data=result)


@router.delete("/installed/{install_id}", summary="卸载插件")
def uninstall_plugin(
    install_id: str,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if install_id.startswith("plugin:local:"):
        from features.desktop.local.plugins import service as local

        try:
            current = local.get(str(user.user_id), install_id)
            result = local.uninstall(str(user.user_id), install_id, current["revision"])
        except PermissionError as exc:
            raise ResourceNotFoundError("plugin", install_id) from exc
        return success_response(data=result)
    result = ps.uninstall_plugin(db, install_id, owner_user_id=str(user.user_id))
    return success_response(data=result)


class InstalledMetaRequest(BaseModel):
    display_name: Optional[str] = Field(None, description="展示名")
    category: Optional[str] = Field(None, description="分类")
    icon: Optional[str] = Field(None, description="图标；空串=清除")


@router.patch("/installed/{install_id}/meta", summary="修改我导入插件的展示信息")
def set_installed_meta(
    install_id: str,
    body: InstalledMetaRequest,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """展示信息（名称/分类/图标）是界面配置：用户自己导入/安装的私有插件由用户在此
    配置；管理员全局插件走 admin 接口，普通用户不可改。"""
    if has_run_capabilities() and install_id.startswith("plugin:local:"):
        from features.desktop.local.plugins.service import set_presentation

        return success_response(
            data=set_presentation(str(user.user_id), install_id, body.model_dump(exclude_none=True))
        )
    return success_response(
        data=ps.set_installed_plugin_meta(
            db,
            install_id,
            owner_user_id=str(user.user_id),
            display_name=body.display_name,
            category=body.category,
            icon=body.icon,
        )
    )


class EnableRequest(BaseModel):
    enabled: bool = Field(..., description="开/关")


@router.patch("/installed/{install_id}/enable", summary="整体开关插件")
def set_enabled(
    install_id: str,
    body: EnableRequest,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    # 云端同步来的插件登记在本机登记表里，业务库没有行——写用户覆盖既不生效也读不回来。
    from features.desktop.capabilities import device_catalog

    if device_catalog.set_plugin_enabled(install_id, body.enabled, user_id=str(user.user_id)):
        return success_response(data={"install_id": install_id, "enabled": body.enabled})

    # Each user toggles on their own (writes a per-user override); global plugins can also be
    # enabled/disabled per user without affecting others.
    result = ps.set_plugin_enabled_for_user(
        db, install_id, enabled=body.enabled, user_id=str(user.user_id)
    )
    return success_response(data=result)
