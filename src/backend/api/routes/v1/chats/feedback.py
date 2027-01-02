"""Assistant feedback endpoints."""

import core.chat.operations.schemas as chat_models
import core.chat.admission.session_context as chat_session_context
import core.foundation.auth.backend as auth_backend
import core.chat.context as chat_context
import core.foundation.db.engine as db_engine
import core.chat.service as chat_services_ChatService_module
from core.chat.evaluation import feedback as evaluation
from core.foundation.harness.registry import feedback_events
from core.foundation.auth.backend import UserContext
from core.foundation.db.models import ChatMessage
from core.foundation.infra.exceptions import ResourceNotFoundError
from core.foundation.infra.logging import get_logger
from core.foundation.infra.responses import success_response
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from core.chat.constants import ADOPT, EVALUATION_COMMENT_MAX

router = APIRouter()

logger = get_logger(__name__)


@router.post("/messages/{message_id}/feedback", summary="消息反馈")
def submit_feedback(
    message_id: str,
    body: chat_models.FeedbackRequest,
    user: UserContext = Depends(auth_backend.get_current_user),
    db: Session = Depends(db_engine.get_db),
):
    """对某条助手回答提交评价：采纳 / 需修改 / 不满意（可附原因维度与说明）。

    rating 接受 ``adopt`` / ``revise`` / ``reject``，旧值 ``like`` / ``dislike`` 仍可用（分别视为采纳、
    不满意）。原因维度只在需修改、不满意时保存。同一用户对同一回答重复提交会覆盖原记录。
    """
    verdict = evaluation.normalize_verdict(body.rating)
    if verdict is None:
        raise HTTPException(status_code=400, detail="rating must be one of adopt / revise / reject")
    reasons = [] if verdict == ADOPT else evaluation.clean_reasons(body.reasons)
    comment = (body.comment or "").strip()[: EVALUATION_COMMENT_MAX] or None

    db_user_id = chat_context.resolve_db_user_id(
        db, chat_session_context.authenticated_user_id(user)
    )
    message = (
        db.query(ChatMessage.chat_id, ChatMessage.role).filter(ChatMessage.message_id == message_id).first()
    )
    if message is None or message.role != "assistant":
        raise ResourceNotFoundError(resource_type="chat_message", resource_id=message_id)
    chat_service = chat_services_ChatService_module.ChatService(db)
    if chat_service.get_session_with_access(message.chat_id, db_user_id) is None:
        raise ResourceNotFoundError(resource_type="chat_message", resource_id=message_id)
    if not evaluation.message_evaluable(db, message_id):
        raise HTTPException(status_code=400, detail="定时任务和循环任务的回答不参与评价")

    record = evaluation.save_feedback(
        db, message_id=message_id, chat_id=message.chat_id, user_id=db_user_id,
        verdict=verdict, reasons=reasons, comment=comment,
    )

    return {"ok": True, "rating": record.rating, **evaluation.feedback_to_dict(record)}
