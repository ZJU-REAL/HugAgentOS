"""A run remembers its prompt versions; its skill versions come from its skill reads."""

from datetime import datetime, timedelta, timezone

import pytest

from core.db.models import (
    ChatRun,
    ChatSession,
    PromptPoolActive,
    PromptPoolVersion,
    SkillCallLog,
    UserShadow,
)
from core.infra.exceptions import ResourceNotFoundError
from core.runs.versions import get_run_versions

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


def test_get_run_versions_reads_prompts_and_first_skill_read(db_session):
    _prompt(db_session, "system", "v3")
    _run(db_session)
    for i, (skill, version) in enumerate([("a", "1.0.2"), ("a", "1.0.3"), ("b", "draft")]):
        db_session.add(SkillCallLog(id=f"s{i}", chat_id="chat-1", skill_id=skill, skill_version=version,
                                    created_at=AT + timedelta(seconds=10 + i)))
    # Another run of the same chat, an hour later, does not belong to this one.
    db_session.add(SkillCallLog(id="late", chat_id="chat-1", skill_id="c", skill_version="9",
                                created_at=AT + timedelta(hours=1)))
    db_session.commit()
    assert get_run_versions(db_session, "run-1") == {
        "prompts": {"system": "v3"},
        "skills": {"a": "1.0.2", "b": "draft"},
    }
    with pytest.raises(ResourceNotFoundError):
        get_run_versions(db_session, "missing")
