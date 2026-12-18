"""Shared timing and liveness policy for suspended human interactions.

The actual wait registries remain close to their tool protocols, but every
long-lived interaction uses the same maximum wait window
(``HUMAN_INTERACTION_*`` in :mod:`core.llm.constants`). ChatRun and its Redis
event stream consume those constants too, so infrastructure cannot expire
before a legitimate user wait does.
"""

from __future__ import annotations

from typing import Optional


def has_pending(chat_id: Optional[str]) -> bool:
    """Whether a live tool in this chat is suspended on a human decision."""

    if not chat_id:
        return False
    from core.llm.tools import confirmation, user_questions

    return confirmation.has_pending(chat_id) or user_questions.has_pending(chat_id)


__all__ = [
    "has_pending",
]
