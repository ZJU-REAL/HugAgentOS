"""Plugin user-facing API — browse/install from marketplace and import external zip packages."""

from __future__ import annotations

import json
import logging
from typing import Dict, List, Optional

from api.deps import require_system_settings
from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.auth.capabilities import can_manage_owned, require_capability, resolve_user_capabilities
from core.capabilities.constants import KIND_PLUGIN
from core.capabilities.mcp.oauth import client_identity
from core.capabilities.mcp.oauth import plugin_sign_in
from core.capabilities.plugins import management as ps
from core.foundation.db.engine import get_db
from core.foundation.harness.registry.run_capabilities import has_run_capabilities
from core.foundation.infra.exceptions import AccessDeniedError, BadRequestError, ResourceNotFoundError
from core.foundation.infra.responses import created_response, success_response
from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from features.marketplace import edition as ml, plugin_market
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

router = APIRouter(prefix="/v1/plugins", tags=["Plugin"])
logger = logging.getLogger(__name__)


def _parse_secrets(secrets: Optional[str]) -> Dict[str, str]:
    if not secrets:
        return {}
    try:
        parsed = json.loads(secrets)
    except (TypeError, ValueError):
        raise BadRequestError(message="secrets 必须是合法 JSON 对象")
    return {str(k): str(v) for k, v in parsed.items()} if isinstance(parsed, dict) else {}


def _require_can_import_plugin(user_id: str, db: Session) -> None:
    require_capability(db, user_id, "can_import_plugin", "管理员未开放导入插件包功能")


def _require_can_install_market_plugin(user_id: str, db: Session) -> None:
    require_capability(db, user_id, "can_install_market_plugin", "管理员未开放从插件市场安装功能")


def _require_plugin_manage(user_id: str, db: Session) -> None:
    if not can_manage_owned(resolve_user_capabilities(db, user_id), "plugin"):
        raise AccessDeniedError(message="管理员未开放插件安装/导入功能", reason="plugin_manage_disabled")


class StartMcpOAuthRequest(BaseModel):
    scopes: List[str] = Field(default_factory=list, max_length=50)
    client_id: str = Field("", max_length=512)
    client_secret: str = Field("", max_length=2000)


class InstallRequest(BaseModel):
    secrets: Dict[str, str] = Field(default_factory=dict, description="凭据键值（按 required_secrets 提供）")


class InstalledMetaRequest(BaseModel):
    display_name: Optional[str] = Field(None, description="展示名")
    category: Optional[str] = Field(None, description="分类")
    icon: Optional[str] = Field(None, description="图标；空串=清除")


class EnableRequest(BaseModel):
    enabled: bool = Field(..., description="开/关")


@router.get("", summary="内置插件包列表")
def list_plugins(user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    return success_response(data={"items": plugin_market.list_plugins(db, owner_user_id=str(user.user_id))})


@router.get("/installed", summary="我已安装的插件")
def list_installed(user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    from features.desktop.capabilities import device_catalog

    uid = str(user.user_id)
    items = ps.list_installed(db, owner_user_id=uid, include_global=True)
    return success_response(data={"items": device_catalog.merge_items(items, device_catalog.plugin_entries(user_id=uid), key="slug")})


@router.get("/installed/{install_id}/detail", summary="已安装插件详情（含组件）")
def get_installed_detail(install_id: str, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    from features.desktop.capabilities import device_catalog

    uid = str(user.user_id)
    if (projected := device_catalog.plugin_detail(install_id, user_id=uid, db=db)) is not None:
        return success_response(data=projected)
    return success_response(data=ps.get_installed_detail(db, install_id, owner_user_id=uid))


@router.get("/installed/{install_id}/mcp-auth", summary="插件连接器的登录状态")
async def get_mcp_authorization(install_id: str, user: UserContext = Depends(get_current_user)):
    return success_response(data={"items": await plugin_sign_in.authorization_status(install_id, str(user.user_id))})


@router.post("/installed/{install_id}/mcp/{server_id}/oauth/start", summary="登录插件连接器")
async def start_mcp_oauth(
    install_id: str, server_id: str, body: StartMcpOAuthRequest,
    request: Request, user: UserContext = Depends(get_current_user),
):
    target = plugin_sign_in.PluginGrantTarget(install_id, server_id, str(user.user_id), [s.strip() for s in body.scopes if s.strip()])
    return success_response(data=await plugin_sign_in.start(
        target, api_base=client_identity.public_api_base(request), client_id=body.client_id, client_secret=body.client_secret,
    ))


@router.delete("/installed/{install_id}/mcp/{server_id}/oauth", summary="退出插件连接器的登录")
def revoke_mcp_oauth(
    install_id: str, server_id: str, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db),
):
    plugin_sign_in.revoke(db, install_id, server_id, str(user.user_id))
    return success_response(data={"server_id": server_id, "authorized": False})


@router.get("/feishu-cli/app/status", summary="查询飞书插件共享应用初始化状态")
def get_feishu_app_status(_: str = Depends(require_system_settings)):
    from integrations.lark.configuration import app_status_dict

    return success_response(data=app_status_dict())


@router.post("/feishu-cli/app/init", summary="从飞书插件页发起共享应用初始化")
async def init_feishu_app(_: str = Depends(require_system_settings)):
    from integrations.lark.service import LarkService

    return success_response(data=await LarkService().start_app_init())


@router.post("/feishu-cli/app/reset", summary="从飞书插件页重置共享应用")
async def reset_feishu_app(_: str = Depends(require_system_settings)):
    from integrations.lark.service import LarkService

    return success_response(data=await LarkService().reset_app())


@router.get("/{slug}", summary="内置插件详情")
def get_plugin(slug: str, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    ml.ensure_item_visible(db, KIND_PLUGIN, slug, str(user.user_id), resource="plugin")
    return success_response(data=ps.get_plugin_detail(slug, db))


@router.post("/{slug}/install", status_code=201, summary="从插件市场安装（私有）")
def install_plugin(
    slug: str, body: InstallRequest = InstallRequest(),
    user: UserContext = Depends(get_current_user), db: Session = Depends(get_db),
):
    uid = str(user.user_id)
    if has_run_capabilities():
        from features.desktop.local.market_install import install_plugin as install_local

        return created_response(data=install_local(db, uid, slug, body.secrets))
    _require_can_install_market_plugin(uid, db)
    ml.ensure_item_visible(db, KIND_PLUGIN, slug, uid, resource="plugin")
    return created_response(data=ps.install_plugin(db, slug, owner_user_id=uid, secrets=body.secrets, created_by=uid))


@router.post("/import", status_code=201, summary="导入外部插件（上传 zip）")
def import_plugin(
    file: UploadFile = File(..., description="插件包 .zip（native / Claude Code / Codex）"),
    secrets: Optional[str] = Form(None, description="凭据 JSON 字符串"),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    uid = str(user.user_id)
    if has_run_capabilities():
        from features.desktop.local.skills.editor import install_archive

        if _parse_secrets(secrets):
            raise BadRequestError(message="本机插件凭据请通过连接配置设置，不写入插件包")
        return created_response(data=install_archive(uid, file.file.read(), "plugin"))
    _require_can_import_plugin(uid, db)
    return created_response(data=ps.import_plugin_from_zip(db, file.file.read(), owner_user_id=uid, secrets=_parse_secrets(secrets), created_by=uid))


@router.delete("/installed/{install_id}", summary="卸载插件")
def uninstall_plugin(install_id: str, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    uid = str(user.user_id)
    if install_id.startswith("plugin:local:"):
        from features.desktop.local.plugins import service as local

        try:
            current = local.get(uid, install_id)
            return success_response(data=local.uninstall(uid, install_id, current["revision"]))
        except PermissionError as exc:
            raise ResourceNotFoundError("plugin", install_id) from exc
    return success_response(data=ps.uninstall_plugin(db, install_id, owner_user_id=uid))


@router.patch("/installed/{install_id}/meta", summary="修改我导入插件的展示信息")
def set_installed_meta(
    install_id: str, body: InstalledMetaRequest,
    user: UserContext = Depends(get_current_user), db: Session = Depends(get_db),
):
    uid = str(user.user_id)
    if has_run_capabilities() and install_id.startswith("plugin:local:"):
        from features.desktop.local.plugins.service import set_presentation

        return success_response(data=set_presentation(uid, install_id, body.model_dump(exclude_none=True)))
    return success_response(data=ps.set_installed_plugin_meta(
        db, install_id, owner_user_id=uid, display_name=body.display_name, category=body.category, icon=body.icon,
    ))


@router.patch("/installed/{install_id}/enable", summary="整体开关插件")
def set_enabled(
    install_id: str, body: EnableRequest,
    user: UserContext = Depends(get_current_user), db: Session = Depends(get_db),
):
    from features.desktop.capabilities import device_catalog

    uid = str(user.user_id)
    if device_catalog.set_plugin_enabled(install_id, body.enabled, user_id=uid):
        return success_response(data={"install_id": install_id, "enabled": body.enabled})
    return success_response(data=ps.set_plugin_enabled_for_user(db, install_id, enabled=body.enabled, user_id=uid))
