"""A run remembers its prompt versions."""

from datetime import datetime, timedelta, timezone

from core.foundation.db.models import (
    ChatRun,
    ChatSession,
    PromptPoolActive,
    PromptPoolVersion,
    UserShadow,
)

AT = datetime(2026, 12, 15, 8, 0, tzinfo=timezone.utc)


def _prompt(db, kind, version_id):
    db.add(PromptPoolVersion(kind=kind, version_id=version_id, name=version_id, parts=[]))
    db.flush()
    db.add(PromptPoolActive(kind=kind, version_id=version_id))


def _run(db, run_id="run-1", **fields):
    if db.get(UserShadow, "u1") is None:
        db.add(UserShadow(user_id="u1", username="u1"))
        db.add(ChatSession(chat_id="chat-1", user_id="u1", title="t"))
        db.flush()
    run = ChatRun(run_id=run_id, chat_id="chat-1", user_id="u1", message_id=f"m-{run_id}",
                  created_at=AT, started_at=AT, completed_at=AT + timedelta(minutes=2), **fields)
    db.add(run)
    db.commit()
    return run


def test_explicit_prompt_versions_are_kept(db_session):
    _prompt(db_session, "system", "v3")
    _run(db_session, prompt_versions={"system": "draft"})
    assert db_session.get(ChatRun, "run-1").prompt_versions == {"system": "draft"}
