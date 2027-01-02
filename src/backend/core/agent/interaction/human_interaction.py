"""Whether a chat is waiting for a person, for whoever would otherwise call its run stuck."""

from __future__ import annotations

from typing import Optional

from core.agent.interaction import confirmation, user_questions


def has_pending(chat_id: Optional[str]) -> bool:
    """Whether a live tool in this chat is suspended on a human decision."""
    if not chat_id:
        return False
    return confirmation.has_pending(chat_id) or user_questions.has_pending(chat_id)
