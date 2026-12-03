"""Chat share link routes."""

import calendar
import json
import secrets
from datetime import datetime, timedelta
from typing import Any, List, Literal, Optional

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field

from core.auth.backend import UserContext, get_current_user
from core.chat import share_store
from core.chat.share_snapshot import build_share_extras
from core.db.threads import run_in_session
from core.infra.exceptions import AccessDeniedError, AppException, BadRequestError
from core.infra.responses import created_response, success_response
from core.infra.time import utc_now

router = APIRouter(prefix="/v1/chat-shares", tags=["Chat Shares"])

SHARE_EXPIRY_OPTION = Literal["3d", "15d", "3m", "permanent"]
SHARE_DURATION_SECONDS = {
    "3d": 3 * 24 * 60 * 60,
    "15d": 15 * 24 * 60 * 60,
}


class ShareMessageItem(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field("", min_length=0)
    is_markdown: bool = False
    created_at: Optional[str] = None
    plan_data: Optional[Any] = None  # structured plan card data (preview / executing / complete)
    # The stored message this item copies. Tool records and files are read from it.
    message_id: Optional[str] = Field(None, max_length=64)
    # Files the sender's page shows on this message; each one is checked before it is shared.
    file_ids: List[str] = Field(default_factory=list, max_length=100)


class CreateChatShareRequest(BaseModel):
    chat_id: str = Field(..., min_length=1)
    title: str = Field("分享会话", min_length=1, max_length=500)
    items: List[ShareMessageItem] = Field(..., min_length=1)
    expiry_option: SHARE_EXPIRY_OPTION = "15d"
    origin_message_ts: Optional[int] = None
    # A share carries the replies' tool records and output files; API callers may turn them off.
    include_tool_calls: bool = True
    include_files: bool = True


class ShareRecordItem(BaseModel):
    share_id: str
    chat_id: str
    origin_message_ts: Optional[int] = None
    title: str
    preview_url: str
    created_at: str
    expires_at: Optional[str] = None
    expiry_option: Optional[SHARE_EXPIRY_OPTION] = None
    created_by: str
    created_by_username: Optional[str] = None
    status: Literal["valid", "expired"]
    view_count: int = 0
    revoked: bool = False


def _add_months(base: datetime, months: int) -> datetime:
    month_index = base.month - 1 + months
    year = base.year + month_index // 12
    month = month_index % 12 + 1
    day = min(base.day, calendar.monthrange(year, month)[1])
    return base.replace(year=year, month=month, day=day)


def _resolve_expiry(option: SHARE_EXPIRY_OPTION, now: datetime) -> tuple[Optional[datetime], Optional[int]]:
    if option == "permanent":
        return None, None
    if option == "3m":
        expires_at = _add_months(now, 3)
        return expires_at, max(1, int((expires_at - now).total_seconds()))
    ttl_seconds = SHARE_DURATION_SECONDS[option]
    return now + timedelta(seconds=ttl_seconds), ttl_seconds


@router.post("", status_code=status.HTTP_201_CREATED, summary="生成会话分享链接")
async def create_chat_share(
    request: CreateChatShareRequest,
    user: UserContext = Depends(get_current_user),
):
    """生成会话分享链接：把传入的消息快照存入分享库并返回预览 URL。

    按 expiry_option（3d/15d/3m/permanent）设置有效期，记录创建者并写入其分享历史。需登录。
    include_tool_calls / include_files 默认打开：工具调用记录与输出文件从该会话已保存的消息里读取，
    文件只保留分享人有权读取、且确实出现在该条消息里的。
    """
    from core.db.reserved_chats import side_chat

    if side_chat(request.chat_id):
        raise BadRequestError("侧边对话不能分享，请在原对话中分享")
    items = [item.model_dump() for item in request.items]
    extras = dict(
        user_id=str(user.user_id),
        chat_id=request.chat_id,
        items=items,
        include_tool_calls=request.include_tool_calls,
        include_files=request.include_files,
    )
    if request.include_tool_calls or request.include_files:
        items = await run_in_session(build_share_extras, **extras)
    else:
        items = build_share_extras(None, **extras)
    now = utc_now()
    expires_at, ttl_seconds = _resolve_expiry(request.expiry_option, now)
    share_id = secrets.token_urlsafe(18)
    payload = {
        "share_id": share_id,
        "chat_id": request.chat_id,
        "origin_message_ts": request.origin_message_ts,
        "title": request.title,
        "items": items,
        "include_tool_calls": request.include_tool_calls,
        "include_files": request.include_files,
        "created_by": user.user_id,
        "created_by_username": user.username,
        "created_at": now.isoformat(),
        "expires_at": expires_at.isoformat() if expires_at else None,
        "expiry_option": request.expiry_option,
    }

    await share_store.set_payload(share_id, payload, ttl_seconds)
    metadata = {
        "share_id": share_id,
        "chat_id": request.chat_id,
        "origin_message_ts": request.origin_message_ts,
        "title": request.title,
        "preview_url": f"/?share={share_id}",
        "created_by": user.user_id,
        "created_by_username": user.username,
        "created_at": payload["created_at"],
        "expires_at": payload["expires_at"],
        "expiry_option": request.expiry_option,
        "view_count": 0,
        "revoked": False,
    }
    await share_store.set_metadata(share_id, metadata)
    await share_store.append_history(user.user_id, share_id, now.timestamp())

    return created_response(
        data={
            "share_id": share_id,
            "preview_url": metadata["preview_url"],
            "expires_at": payload["expires_at"],
            "expiry_option": request.expiry_option,
        },
        message="Chat share created successfully",
    )


@router.get("", summary="获取当前用户的分享记录")
async def list_chat_shares(
    user: UserContext = Depends(get_current_user),
):
    """列出当前用户创建的全部分享记录，并按当前时间标注 valid / expired 状态。需登录。"""
    share_ids = await share_store.list_share_ids(user.user_id)
    now = utc_now()
    records: List[dict] = []

    for share_id in share_ids:
        raw = await share_store.get_metadata(share_id)
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            continue

        payload["view_count"] = max(0, int(payload.get("view_count") or 0))
        payload["revoked"] = bool(payload.get("revoked"))
        payload["status"] = share_store.resolve_status(payload, now)
        records.append(ShareRecordItem(**payload).model_dump())

    return success_response(data={"items": records}, message="Chat share records retrieved successfully")


@router.get("/{share_id}", summary="获取会话分享内容")
async def get_chat_share(share_id: str):
    """按 share_id 读取分享的会话内容（公开访问，无需登录）。

    链接失效、已撤销或不存在均返回 404；每次成功读取会把浏览计数加一。
    """
    raw = await share_store.get_payload(share_id)
    if not raw:
        raise AppException(code=40001, message="链接已失效", status_code=404)

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AppException(code=50001, message="分享内容损坏", status_code=500) from exc

    raw_meta = await share_store.get_metadata(share_id)
    metadata = None
    if raw_meta:
        try:
            metadata = json.loads(raw_meta)
        except json.JSONDecodeError:
            metadata = None

    if isinstance(metadata, dict) and metadata.get("revoked"):
        raise AppException(code=40001, message="链接已失效", status_code=404)

    if isinstance(metadata, dict):
        metadata["view_count"] = max(0, int(metadata.get("view_count") or 0)) + 1
        await share_store.set_metadata(share_id, metadata)

    return success_response(data=payload, message="Chat share retrieved successfully")


@router.post("/{share_id}/revoke", summary="终止会话分享链接访问")
async def revoke_chat_share(
    share_id: str,
    user: UserContext = Depends(get_current_user),
):
    """终止分享链接的访问：把链接标记为已撤销，访客访问将返回失效。

    仅链接创建者可操作（非属主 403）；记录保留，可再通过 restore 恢复。需登录。
    """
    raw_meta = await share_store.get_metadata(share_id)
    if not raw_meta:
        raise AppException(code=40001, message="链接不存在或已失效", status_code=404)

    try:
        metadata = json.loads(raw_meta)
    except json.JSONDecodeError as exc:
        raise AppException(code=50001, message="分享记录损坏", status_code=500) from exc

    if metadata.get("created_by") != user.user_id:
        raise AccessDeniedError("无权操作该分享链接")

    metadata["revoked"] = True
    metadata["view_count"] = max(0, int(metadata.get("view_count") or 0))
    await share_store.set_metadata(share_id, metadata)

    return success_response(
        data={"share_id": share_id, "status": "expired"},
        message="Chat share revoked successfully",
    )


@router.post("/{share_id}/restore", summary="恢复会话分享链接访问")
async def restore_chat_share(
    share_id: str,
    user: UserContext = Depends(get_current_user),
):
    """恢复已撤销分享链接的访问（撤销操作的逆操作）。

    仅创建者可操作（非属主 403）；若链接已超过有效期则无法恢复，返回 400。需登录。
    """
    raw_meta = await share_store.get_metadata(share_id)
    if not raw_meta:
        raise AppException(code=40001, message="链接不存在或已失效", status_code=404)

    try:
        metadata = json.loads(raw_meta)
    except json.JSONDecodeError as exc:
        raise AppException(code=50001, message="分享记录损坏", status_code=500) from exc

    if metadata.get("created_by") != user.user_id:
        raise AccessDeniedError("无权操作该分享链接")

    expires_at_raw = metadata.get("expires_at")
    if not expires_at_raw:
        expires_at = None
    else:
        try:
            expires_at = datetime.fromisoformat(expires_at_raw) if isinstance(expires_at_raw, str) else None
        except ValueError:
            expires_at = None

    if expires_at is not None and expires_at <= utc_now():
        raise BadRequestError("链接已超过有效期，无法恢复访问")

    metadata["revoked"] = False
    metadata["view_count"] = max(0, int(metadata.get("view_count") or 0))
    await share_store.set_metadata(share_id, metadata)

    return success_response(
        data={"share_id": share_id, "status": "valid"},
        message="Chat share restored successfully",
    )


@router.delete("/{share_id}", summary="删除会话分享记录")
async def delete_chat_share(
    share_id: str,
    user: UserContext = Depends(get_current_user),
):
    """彻底删除分享记录：移除分享内容、元数据及创建者历史，链接永久失效。

    仅创建者可操作（非属主 403）；与撤销不同，删除不可恢复。需登录。
    """
    raw_meta = await share_store.get_metadata(share_id)
    if not raw_meta:
        raise AppException(code=40001, message="分享记录不存在", status_code=404)

    try:
        metadata = json.loads(raw_meta)
    except json.JSONDecodeError as exc:
        raise AppException(code=50001, message="分享记录损坏", status_code=500) from exc

    if metadata.get("created_by") != user.user_id:
        raise AccessDeniedError("无权操作该分享链接")

    await share_store.delete_payload(share_id)
    await share_store.delete_metadata(share_id)
    await share_store.remove_history(user.user_id, share_id)

    return success_response(
        data={"share_id": share_id},
        message="Chat share deleted successfully",
    )
