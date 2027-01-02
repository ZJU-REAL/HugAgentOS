"""Database-paged search over chat titles and message text.

Sessions are filtered and paged in SQL; no ORM messages/results are loaded
until after the authorized page has been selected.
"""

from core.foundation.db.models import ChatMessage, ChatSession
from core.foundation.db.reserved_chats import ordinary_chat_filter
from sqlalchemy import and_, case, null, or_, select


def _snippet(content, query):
    content = (content or "").replace("\n", " ")
    at = content.lower().find(query.lower())
    start = max(0, at - 15)
    end = min(len(content), start + 30)
    return ("..." if start else "") + content[start:end] + ("..." if end < len(content) else "")


def search_sessions(db, user_id, query, page=1, page_size=20, scope="title"):
    # Treat user input literally (especially % and _) consistently in title/body.
    pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    title_match = ChatSession.title.ilike(pattern, escape="\\")
    content_match = and_(
        ChatMessage.chat_id == ChatSession.chat_id,
        ChatMessage.role.in_(("user", "assistant")),
        ChatMessage.content.ilike(pattern, escape="\\"),
    )
    exists = select(1).where(content_match).correlate(ChatSession).exists()
    eligible = db.query(ChatSession).filter(
        ChatSession.user_id == user_id,
        ChatSession.deleted_at.is_(None),
        ordinary_chat_filter(ChatSession.chat_id),
        or_(title_match, exists) if scope == "all" else title_match,
    )
    total = eligible.count()
    first_content = (
        select(ChatMessage.content)
        .where(content_match)
        .order_by(ChatMessage.chat_seq)
        .limit(1)
        .correlate(ChatSession)
        .scalar_subquery()
    )
    body = case((title_match, None), else_=first_content) if scope == "all" else None
    rows = (
        eligible.add_columns(
            title_match.label("title_match"),
            (body if body is not None else null()).label("snippet_source"),
        )
        .order_by(title_match.desc(), ChatSession.updated_at.desc(), ChatSession.chat_id)
        .offset((max(1, page) - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return [
        dict(
            session=session,
            match_type="title" if is_title else "content",
            matched_snippet=None if is_title else _snippet(content, query),
        )
        for session, is_title, content in rows
    ], total
