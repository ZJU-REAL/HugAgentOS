"""工具执行权限档 API（/v1/tool-approval）。

输入框工具栏权限胶囊的数据源：逐项确认 / 替我批准 / 完全放开。档位**每个用户一份**，每次对话
装配时交给 ``core.agent.tools.permissions`` 决定工具调用要不要停下来问用户。

网页端与桌面端共用这一档，本机执行策略由 ``features.desktop.local.grants.policy_for_gate()``
按它翻译；``/v1/local/grants``、``/v1/local/policy`` 管的是"本机哪些目录能动"，与本档位是两件事。
"""

from __future__ import annotations

from typing import Literal

from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.db.engine import get_db
from core.foundation.infra.responses import success_response
from core.workspace.sandbox.permissions.approval import normalize_approval_mode
from core.foundation.auth.accounts.users import UserService
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

router = APIRouter(prefix="/v1/tool-approval", tags=["Tool Approval"])

_METADATA_KEY = "tool_approval_mode"


class ApprovalModeBody(BaseModel):
    mode: Literal["ask", "auto", "full"]


@router.get("", summary="获取当前工具执行权限档")
def get_tool_approval_mode(
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    settings = UserService(db).get_user_settings(str(user.user_id))
    if user.public_chat_visitor:
        from core.chat.sharing.public_links import visitor_approval_mode
        mode = visitor_approval_mode(db, user, settings.get(_METADATA_KEY))
    else:
        mode = normalize_approval_mode(settings.get(_METADATA_KEY))
    return success_response(data={"mode": mode})


@router.put("", summary="设置工具执行权限档")
def set_tool_approval_mode(
    body: ApprovalModeBody,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    mode = normalize_approval_mode(body.mode)
    if user.public_chat_visitor:
        from core.chat.sharing.public_links import set_visitor_approval_mode
        set_visitor_approval_mode(db, user, mode)
    else:
        UserService(db).update_user_metadata(user_id=str(user.user_id), patch={_METADATA_KEY: mode})
    return success_response(data={"mode": mode}, message="已切换权限档")
