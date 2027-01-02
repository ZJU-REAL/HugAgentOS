"""Inbound channel bots: /v1/channels/*"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.db.engine import get_db
from core.foundation.db.threads import run_in_session
from core.foundation.infra.exceptions import BadRequestError
from core.foundation.infra.responses import created_response, success_response
from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse, PlainTextResponse
from integrations.channels.protocol import ChannelCaps
from integrations.channels.registry import get_adapter, list_adapters
from integrations.channels.service import ChannelService, bot_to_dict
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

router = APIRouter(prefix="/v1/channels", tags=["Channels"])


class _ResourceScope(BaseModel):
    kb_ids: Optional[List[str]] = None
    skill_ids: Optional[List[str]] = None


class CreateBotRequest(BaseModel):
    execution_location: Literal["cloud", "local"] = "cloud"
    local_binding_id: Optional[str] = Field(None, max_length=64)
    channel_type: str = Field("lark", description="渠道类型")
    app_id: str = Field(..., description="应用 App ID", max_length=128)
    app_secret: str = Field(..., description="应用 App Secret")
    encrypt_key: Optional[str] = Field(None, description="飞书 Encrypt Key（webhook 加密时填）")
    verification_token: Optional[str] = Field(None, description="飞书 Verification Token（webhook 模式填）")
    extra: Optional[Dict[str, str]] = Field(None, description="渠道附加凭据（按 credential_fields 提供）")
    display_name: Optional[str] = Field(None, max_length=100)
    transport: str = Field("long_conn", description="long_conn | webhook")
    resource_scope: Optional[_ResourceScope] = None
    agent_id: Optional[str] = Field(None, description="绑定的子智能体 ID；空 = 主智能体")
    group_listen_mode: str = Field("mention_only", description="群聊旁听：mention_only | observe_all")


class UpdateBotRequest(BaseModel):
    display_name: Optional[str] = Field(None, max_length=100)
    enabled: Optional[bool] = None
    resource_scope: Optional[_ResourceScope] = None
    group_listen_mode: Optional[str] = Field(None, description="群聊旁听模式；不传 = 不改")
    agent_id: Optional[str] = Field(None, description="改绑的子智能体 ID；null = 解绑回主智能体")


def _caps_to_dict(caps: ChannelCaps) -> Dict[str, Any]:
    return {
        "channel_type": caps.channel_type,
        "max_message_len": caps.max_message_len,
        "supports_markdown": caps.supports_markdown,
        "supports_long_conn": caps.supports_long_conn,
        "supports_group_observe": getattr(caps, "supports_group_observe", False),
        "bind_mode": getattr(caps, "bind_mode", "credentials"),
        "credential_fields": list(getattr(caps, "credential_fields", ("app_id", "app_secret"))),
    }


def _require_local_binding(execution_location: str, local_binding_id: Optional[str]) -> None:
    if (execution_location == "local") != bool(local_binding_id):
        raise BadRequestError("选择本机需要当前桌面设备授权")


@router.get("/adapters", summary="支持的渠道类型及能力")
async def list_channel_adapters():
    out: List[Dict[str, Any]] = []
    for ct in list_adapters():
        try:
            out.append(_caps_to_dict(get_adapter(ct).caps))
        except Exception:  # noqa: BLE001
            continue
    return success_response(data={"adapters": out})


@router.get("/bots", summary="我的机器人列表")
def list_my_bots(
    agent_id: Optional[str] = None,
    main_only: bool = False,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from integrations.channels.relay import ChannelRelayService, execution

    bots = ChannelService(db).list_bots(str(user.user_id), agent_id=agent_id, main_only=main_only)
    relay = ChannelRelayService(db)
    return success_response(
        data={
            "bots": [
                {
                    **bot_to_dict(bot),
                    "device_online": relay.online(execution(bot).get("binding_id")) if execution(bot) else None,
                }
                for bot in bots
            ]
        }
    )


@router.get("/conversations", summary="我的渠道会话（供定时投递选择目标）")
def list_my_conversations(user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    from integrations.channels.service import list_owner_conversations

    return success_response(data={"conversations": list_owner_conversations(db, str(user.user_id))})


@router.post("/bots", status_code=status.HTTP_201_CREATED, summary="绑定新机器人")
async def create_bot(body: CreateBotRequest, user: UserContext = Depends(get_current_user)):
    from integrations.channels.service import create_bot as register

    _require_local_binding(body.execution_location, body.local_binding_id)
    conn = await register(
        str(user.user_id),
        channel_type=body.channel_type,
        app_id=body.app_id,
        app_secret=body.app_secret,
        encrypt_key=body.encrypt_key,
        verification_token=body.verification_token,
        extra_credentials=body.extra,
        display_name=body.display_name,
        transport=body.transport,
        resource_scope=body.resource_scope.model_dump() if body.resource_scope else None,
        agent_id=body.agent_id,
        group_listen_mode=body.group_listen_mode,
        local_binding_id=body.local_binding_id,
    )
    data = bot_to_dict(conn)
    if conn.transport == "webhook":
        data["webhook_path"] = f"/v1/channels/{conn.channel_id}/webhook"
    return created_response(data=data)


@router.patch("/bots/{channel_id}", summary="更新机器人（启停 / 名称 / 资源白名单）")
def update_bot(
    channel_id: str,
    body: UpdateBotRequest,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    conn = ChannelService(db).update_bot(
        str(user.user_id),
        channel_id,
        display_name=body.display_name,
        enabled=body.enabled,
        resource_scope=body.resource_scope.model_dump() if body.resource_scope else None,
        resource_scope_set=body.resource_scope is not None,
        agent_id=body.agent_id,
        agent_id_set="agent_id" in body.model_fields_set,
        group_listen_mode=body.group_listen_mode,
    )
    return success_response(data=bot_to_dict(conn))


@router.delete("/bots/{channel_id}", summary="删除机器人并清除凭据")
def delete_bot(channel_id: str, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    ChannelService(db).delete_bot(str(user.user_id), channel_id)
    return success_response(data={"deleted": True})


@router.post("/bots/{channel_id}/test", summary="测试机器人凭据连通性")
async def test_bot(channel_id: str, user: UserContext = Depends(get_current_user)):
    from integrations.channels.service import test_bot as check

    return success_response(data=await check(str(user.user_id), channel_id))


@router.post("/weixin/bind/start", summary="微信扫码绑定：取二维码")
async def weixin_bind_start(
    agent_id: Optional[str] = None,
    execution_location: Literal["cloud", "local"] = "cloud",
    local_binding_id: Optional[str] = None,
    user: UserContext = Depends(get_current_user),
):
    from integrations.channels.service import start_weixin_bind

    _require_local_binding(execution_location, local_binding_id)
    return success_response(
        data=await start_weixin_bind(str(user.user_id), agent_id=agent_id, local_binding_id=local_binding_id)
    )


@router.get("/weixin/bind/{bind_id}/status", summary="微信扫码绑定：轮询扫码状态")
async def weixin_bind_status(bind_id: str, user: UserContext = Depends(get_current_user)):
    from integrations.channels.service import poll_weixin_bind

    return success_response(data=await poll_weixin_bind(str(user.user_id), bind_id))


@router.get("/{channel_id}/webhook", summary="渠道 webhook URL 校验（公开，企业微信用）")
def channel_webhook_verify(channel_id: str, request: Request, db: Session = Depends(get_db)):
    return PlainTextResponse(content=ChannelService(db).handle_webhook_get(channel_id, dict(request.query_params)))


@router.post("/{channel_id}/webhook", summary="渠道 webhook 入口（公开）")
async def channel_webhook(channel_id: str, request: Request):
    body = await request.body()
    headers = {k.lower(): v for k, v in request.headers.items()}
    headers.update({k.lower(): v for k, v in request.query_params.items()})
    result, inbound = await run_in_session(lambda db: ChannelService(db).handle_webhook(channel_id, headers, body))
    if inbound is not None:
        from core.foundation.infra.concurrency.background import spawn
        from integrations.channels.inbound import handle_inbound

        spawn(handle_inbound(inbound), name="channel.handle_inbound")
    return JSONResponse(content=result)
