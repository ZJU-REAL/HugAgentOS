"""Ownership and interrupted-run checks shared by pending interactions."""


import core.chat.service as chat_services_ChatService_module
from core.db.threads import run_in_session
from sqlalchemy.orm import Session


def _detect_chat_run_interrupted(db: Session, chat_id: str) -> bool:
    """Detect whether the chat's most recent run failed due to a server restart (within 30 minutes).

    Used to distinguish whether a ``/file-confirm`` stale result is an ordinary timeout reclaim,
    or a server restart that killed the whole agent task — in the latter case the user must resend
    the message, and a timeout-style hint would be very confusing.

    Returns False on any exception (stays compatible with the legacy stale path).
    """
    try:
        from datetime import timedelta

        from core.infra.time import utc_now

        from core.db.models import ChatRun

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
    except (
        Exception
    ):  # noqa: BLE001 — on detection failure fall back to the old path; must not affect the main confirm flow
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
