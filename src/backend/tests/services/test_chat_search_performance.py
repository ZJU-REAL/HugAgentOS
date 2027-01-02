"""Search contracts: message text, tenant boundaries and bounded query count."""

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from core.foundation.db.models import ChatSession, ChatMessage
from core.foundation.db.repository.chat import ChatSessionRepository


def test_search_pages_in_database_without_n_plus_one(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'search.db'}")
    ChatSession.__table__.create(engine)
    ChatMessage.__table__.create(engine)
    with Session(engine) as db:
        for i in range(80):
            db.add(ChatSession(chat_id=f"c{i:03}", user_id="owner", title="conversation"))
            db.add(
                ChatMessage(
                    message_id=f"m{i}",
                    chat_id=f"c{i:03}",
                    role="assistant",
                    chat_seq=1,
                    content="visible needle answer",
                )
            )
        db.add(ChatSession(chat_id="private", user_id="other", title="needle private"))
        db.add(ChatSession(chat_id="unrelated", user_id="owner", title="other topic"))
        db.add(
            ChatMessage(
                message_id="h",
                chat_id="unrelated",
                role="assistant",
                chat_seq=1,
                content="public answer",
            )
        )
        db.commit()
        statements = []
        event.listen(engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
        results, total = ChatSessionRepository(db).search(
            "owner", "needle", page=2, page_size=10, scope="all"
        )
        assert total == 80
        assert len(results) == 10
        assert all(
            r["match_type"] == "content" and "needle" in r["matched_snippet"] for r in results
        )
        assert len(statements) <= 3, f"query count grows with matches: {len(statements)}"
    engine.dispose()
