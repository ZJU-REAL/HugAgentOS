"""Ownership and interrupted-run checks shared by pending interactions."""

from datetime import timedelta

import core.chat.service as chat_services_ChatService_module
from core.foundation.db.models import ChatRun
from core.foundation.db.threads import run_in_session
from core.foundation.infra.responses import success_response
from core.foundation.infra.time import utc_now
from fastapi import HTTPException
from sqlalchemy.orm import Session


def _detect_chat_run_interrupted(db: Session, chat_id: str) -> bool:
    """Whether the chat's most recent run failed because of a server restart (within 30 minutes).

    Tells an ordinary timeout from a restart that killed the whole agent task, where the user must
    resend the message. Any failure here reads as False: it must not affect the main flow.
    """
    try:
        cutoff = utc_now() - timedelta(minutes=30)
        recent = (
            db.query(ChatRun.error_message)
            .filter(ChatRun.chat_id == chat_id)
            .filter(ChatRun.status == "failed")
            .filter(ChatRun.completed_at > cutoff)
            .order_by(ChatRun.completed_at.desc())
            .first()
        )
        if recent is None:
            return False
        err = (recent.error_message or "").lower()
        return "server restarted" in err or "server_restart" in err
    except Exception:  # noqa: BLE001
        return False


def _owns_pending_chat(db, chat_id, user_id):
    return chat_services_ChatService_module.ChatService(db).get_session(chat_id, user_id) is not None


def _owned_pending_chats(db, chat_ids, user_id):
    """The subset of ``chat_ids`` that ``_owns_pending_chat`` accepts, in one query.

    The pending registries hold every user's chats, so checking them one by one cost
    the sidebar listings one worker-thread hop and one session per pending chat.
    """
    return chat_services_ChatService_module.ChatService(db).owned_session_ids(chat_ids, user_id)


async def owned_pending_chat_ids(chat_ids, user_id):
    """``chat_ids`` (a shared pending registry, every user's chats) narrowed to this user's, in order."""
    if not chat_ids:
        return []
    owned = await run_in_session(_owned_pending_chats, chat_ids, user_id)
    return [chat_id for chat_id in chat_ids if chat_id in owned]


async def require_owned_pending_chat(chat_id, user_id):
    if not await run_in_session(_owns_pending_chat, chat_id, user_id):
        raise HTTPException(status_code=404, detail="会话不存在或无权访问")


async def stale_response(chat_id, fields, expired_message):
    """200 + ``stale`` for an interaction that is no longer pending.

    Expiry is not the user's fault, so the frontend dismisses the card with a hint instead of
    popping an error; an interruption by a server restart gets the clearer "please resend" one.
    """
    interrupted = await run_in_session(_detect_chat_run_interrupted, chat_id)
    return success_response(
        data={
            **fields,
            "stale": True,
            "chat_interrupted": interrupted,
            "message": (
                "上次会话因服务端重启未完成，请重新发送您的消息" if interrupted else expired_message
            ),
        }
    )
