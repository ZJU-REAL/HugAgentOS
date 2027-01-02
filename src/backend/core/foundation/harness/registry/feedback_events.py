"""Answer-evaluation events for installed modules.

``api/routes/v1/chats/feedback.py`` reports every saved evaluation here after it commits; modules
register listeners in ``extension.setup()`` (the correction loop raises a quality ticket when a
user rejects an answer). Listeners run in the request's worker thread with its session and must
be quick: queue work, do not call models. A failing listener is logged and never fails the request.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, List, Optional

from core.foundation.infra.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class FeedbackEvent:
    feedback_id: str
    message_id: str
    chat_id: str
    user_id: str
    verdict: str  # adopt / revise / reject
    reasons: List[str] = field(default_factory=list)
    comment: Optional[str] = None


FeedbackListener = Callable[[Any, FeedbackEvent], None]

_LISTENERS: List[FeedbackListener] = []


def register_feedback_listener(listener: FeedbackListener) -> None:
    if listener not in _LISTENERS:
        _LISTENERS.append(listener)


def emit_feedback(db: Any, event: FeedbackEvent) -> None:
    for listener in list(_LISTENERS):
        try:
            listener(db, event)
        except Exception:  # noqa: BLE001 - an evaluation is saved whatever a listener does
            logger.warning("feedback listener %r failed", listener, exc_info=True)
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                pass
