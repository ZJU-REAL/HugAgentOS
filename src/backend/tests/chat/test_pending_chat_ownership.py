"""Pending-interaction listings check ownership of all candidate chats in one query."""

from datetime import datetime, timezone

from sqlalchemy import event

from api.routes.v1.chats.pending_access import _owned_pending_chats, _owns_pending_chat
from core.foundation.db.models import ChatSession, UserShadow


def test_batch_ownership_matches_single_chat_check(db_session):
    db = db_session
    db.add_all([UserShadow(user_id="owner", username="owner"), UserShadow(user_id="other", username="other")])
    db.flush()
    db.add_all(
        [
            ChatSession(chat_id="mine", user_id="owner", title="mine"),
            ChatSession(chat_id="theirs", user_id="other", title="theirs"),
            ChatSession(
                chat_id="mine-deleted",
                user_id="owner",
                title="deleted",
                deleted_at=datetime.now(timezone.utc),
            ),
        ]
    )
    db.commit()
    candidates = ["theirs", "mine", "missing", "mine-deleted", "pa_chat_owner", "mine"]

    statements = []
    listener = lambda *args: statements.append(args[2])  # noqa: E731
    event.listen(db.get_bind(), "before_cursor_execute", listener)
    try:
        owned = _owned_pending_chats(db, candidates, "owner")
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", listener)

    assert owned == {"mine"}
    assert owned == {cid for cid in candidates if _owns_pending_chat(db, cid, "owner")}
    assert len(statements) == 1
    assert _owned_pending_chats(db, [], "owner") == set()
