"""Pending tool confirmations and user decision endpoints."""

import core.chat.operations.schemas as chat_models
import api.routes.v1.chats.pending_access as chat_pending_access
import core.auth.backend as auth_backend
from core.auth.backend import UserContext
from core.infra.responses import success_response
from fastapi import APIRouter, Depends, HTTPException
from core.sandbox.constants import KIND_DESIGN_PICK

router = APIRouter()


@router.get("/pending-confirms", summary="批量查询本人会话的待确认我的空间写操作")
async def list_pending_confirms(
    user: UserContext = Depends(auth_backend.get_current_user),
):
    """前端刷新/首屏加载时一次性拉取——用于在侧边栏对应会话上点亮蓝点。

    注册表跨 worker 共享（所有用户的待确认都在里面），候选 chat_id 用一次查询
    做归属校验，只下发本人会话。

    注意：本路由必须声明在 ``GET /{chat_id}`` **之前**，否则会被 path
    参数路由吞掉（FastAPI 按声明顺序匹配）。
    """
    from core.llm.tools import confirmation as _mc

    items = []
    pending = await _mc.list_pending_chat_ids_shared()
    for cid in await chat_pending_access.owned_pending_chat_ids(pending, user.user_id):
        # The latest one alone could be a design_pick masking an earlier
        # write-confirm, whose blue dot would then never light up: prefer the latest write-confirm.
        pendings = await _mc.get_all_pending_shared(cid)
        if not pendings:
            continue
        confirms = [p for p in pendings if p.get("kind") != KIND_DESIGN_PICK]
        rec = confirms[-1] if confirms else pendings[-1]
        items.append({"chat_id": cid, **rec})
    return success_response(data={"items": items})


@router.get("/{chat_id}/pending-confirm", summary="查询会话是否有待确认的我的空间写操作")
async def get_pending_confirm(
    chat_id: str,
    user: UserContext = Depends(auth_backend.get_current_user),
):
    """前端刷新/切回该会话时恢复确认条（§13）。无待确认项时 pendings=[]。"""
    await chat_pending_access.require_owned_pending_chat(chat_id, user.user_id)

    from core.llm.tools import confirmation as _mc

    # Parallel tool calls can register several confirmations; the frontend restores the whole queue.
    return success_response(data={"pendings": await _mc.get_all_pending_shared(chat_id)})


@router.post("/{chat_id}/file-confirm", summary="确认/拒绝对我的空间的写操作")
async def file_confirm(
    chat_id: str,
    body: chat_models.FileConfirmBody,
    user: UserContext = Depends(auth_backend.get_current_user),
):
    """用户带外批准/拒绝一次对「我的空间」的 Write/Edit/Delete/Move（§13）。

    模型**无法**自批——确认只能经此端点。批准后原工具调用恢复执行，
    不重试整个操作；拒绝则模型据工具反馈调整后续行为。
    """
    await chat_pending_access.require_owned_pending_chat(chat_id, user.user_id)

    from core.llm.tools import confirmation as _mc

    res = await _mc.set_decision_shared(
        chat_id, body.confirm_id, body.decision, option_id=body.option_id
    )
    if not res.get("ok"):
        if res.get("reason") == "stale":
            return await chat_pending_access.stale_response(
                chat_id, {"ok": False}, res.get("error", "该确认已失效")
            )
        raise HTTPException(status_code=400, detail=res.get("error", "确认失败"))
    return success_response(data=res)
