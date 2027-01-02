"""Side chats: hidden child conversations opened from a passage of a parent chat."""

from typing import Optional
from uuid import UUID

from core.chat.schemas import QuotedFollowUpItem
from core.chat.sessions.side_chats import SideChatError, SideChatService
from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.db.engine import get_db
from core.foundation.infra.responses import created_response, success_response
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

router = APIRouter(prefix="/v1/chats", tags=["Sessions"])


class CreateSideChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    anchor_message_id: Optional[str] = Field(None, min_length=1, max_length=64)
    # Absent when the side chat is opened from the canvas new-tab page rather than a selection.
    quote: Optional[QuotedFollowUpItem] = None


def _http_error(exc: SideChatError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)})


@router.post("/{chat_id}/side-chats", status_code=201, summary="在侧边提问：创建侧边对话")
def create_side_chat(
    chat_id: str,
    request: CreateSideChatRequest,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        data = SideChatService(db).create(
            chat_id,
            str(user.user_id),
            request.request_id,
            request.anchor_message_id,
            request.quote.model_dump(mode="json", exclude_none=True) if request.quote else None,
        )
    except SideChatError as exc:
        raise _http_error(exc) from exc
    return created_response(data=data)


@router.get("/{chat_id}/side-chats", summary="列出会话的侧边对话")
def list_side_chats(
    chat_id: str,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        items = SideChatService(db).list(chat_id, str(user.user_id))
    except SideChatError as exc:
        raise _http_error(exc) from exc
    return success_response(data={"items": items})
