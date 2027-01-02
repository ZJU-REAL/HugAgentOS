"""Generate follow-up suggestions after a finished turn, in the background."""

from __future__ import annotations

import asyncio

from core.chat.service import ChatService
from core.chat.suggestions.followups import get_followup_generator
from core.foundation.db.threads import run_in_session
from core.foundation.infra.concurrency.background import spawn
from core.foundation.infra.logging import get_logger

logger = get_logger(__name__)


def _store(db, message_id: str, questions: list) -> None:
    ChatService(db).update_message_extra_data(message_id, {"follow_up_questions": questions})


async def _suggest(run_id: str, user_msg: str, response: str, msg_id: str) -> None:
    try:
        questions = await asyncio.wait_for(
            get_followup_generator().generate(user_msg, response, run_id=run_id), timeout=10
        )
        if questions:
            await run_in_session(_store, msg_id, questions)
    except Exception as exc:
        logger.warning("background_followup_failed", error=str(exc))


def spawn_suggestions(*, run_id: str, user_msg: str, response: str, msg_id: str) -> None:
    """Generate follow-up suggestions for the finished turn in the background."""
    spawn(_suggest(run_id, user_msg, response, msg_id), name=f"chat_followups:{run_id}")
