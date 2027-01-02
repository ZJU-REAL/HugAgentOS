"""User-message length limits: 100000 characters end to end."""

from __future__ import annotations

import pytest
from core.chat.schemas import ChatRequest
from core.chat.operations.schemas import EditAndResendRequest, SteerChatRunRequest
from core.chat.service import ChatService
from core.foundation.db.models import ChatMessage, ChatSession
from pydantic import ValidationError

LIMIT = 100_000


@pytest.mark.parametrize(
    "build, limit",
    [
        (lambda text: ChatRequest(chat_id="c", message=text), LIMIT),
        (lambda text: EditAndResendRequest(message_index=0, new_content=text), LIMIT),
        # chat_steer_queue.message keeps its 10000-character CHECK.
        (lambda text: SteerChatRunRequest(steer_id="s", message=text), 10_000),
    ],
)
def test_requests_accept_the_limit_and_reject_one_more(build, limit):
    build("x" * limit)
    with pytest.raises(ValidationError):
        build("x" * (limit + 1))


def test_longest_accepted_message_is_stored_verbatim(db_session):
    db_session.add(ChatSession(chat_id="chat_long", user_id="u1", title="long"))
    db_session.commit()
    line = "def f():\n    return 1\n"
    pasted = line * (LIMIT // len(line)) + "#" * (LIMIT % len(line))
    assert len(pasted) == LIMIT

    ChatService(db_session).add_message("chat_long", "user", pasted, message_id="m_long")

    db_session.expire_all()
    stored = db_session.get(ChatMessage, "m_long").content
    assert stored == pasted
