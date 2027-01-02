"""Give the chats of an existing database a read position when the table is created."""

from core.foundation.db.models import ChatMessage, ChatReadState, ChatSession
from core.foundation.infra.time import utc_now
from sqlalchemy import exists, func, literal, select

_TABLE = ChatReadState.__table__


def seed_read_states(connection) -> int:
    """Treat every existing chat as read up to its latest message (owner only, idempotent).

    Only chats without a row are seeded, so re-running it never moves a position.
    """
    sessions = ChatSession.__table__
    messages = ChatMessage.__table__
    latest = (
        select(func.coalesce(func.max(messages.c.chat_seq), 0))
        .where(messages.c.chat_id == sessions.c.chat_id)
        .scalar_subquery()
    )
    missing = ~exists().where(
        _TABLE.c.user_id == sessions.c.user_id, _TABLE.c.chat_id == sessions.c.chat_id
    )
    now = utc_now()
    source = select(
        sessions.c.user_id, sessions.c.chat_id, latest, literal(now, _TABLE.c.read_at.type)
    ).where(sessions.c.deleted_at.is_(None), missing)
    result = connection.execute(
        _TABLE.insert().from_select(["user_id", "chat_id", "read_seq", "read_at"], source)
    )
    return int(result.rowcount or 0)
