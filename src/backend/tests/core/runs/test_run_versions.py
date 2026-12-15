"""A run remembers its prompt versions; its skill versions come from its skill reads."""

from datetime import datetime, timedelta, timezone

import pytest

from core.agent_runtime import shadow
from core.db.models import (
    ChatRun,
    ChatSession,
    PromptPoolActive,
    PromptPoolVersion,
    SkillCallLog,
    ToolCallLog,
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


def test_a_run_records_the_prompt_versions_active_when_admitted(db_session):
    _prompt(db_session, "system", "v3")
    _prompt(db_session, "correction", "default")
    db_session.commit()
    _run(db_session)
    assert db_session.get(ChatRun, "run-1").prompt_versions == {"system": "v3", "correction": "default"}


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


def test_load_recorded_calls_in_order_with_truncation(db_session):
    _run(db_session)
    rows = [
        ("t2", "lookup", {"q": "b"}, {"_truncated": True, "_preview": "partial"}, True, 20),
        ("t1", "lookup", {"q": "a"}, "full", False, 10),
        ("late", "lookup", {"q": "z"}, "x", False, 3600),
    ]
    for log_id, name, args, result, truncated, offset in rows:
        db_session.add(ToolCallLog(id=log_id, chat_id="chat-1", tool_name=name, tool_args=args,
                                   tool_result=result, result_truncated=truncated,
                                   started_at=AT + timedelta(seconds=offset),
                                   created_at=AT + timedelta(seconds=offset)))
    db_session.commit()
    calls = shadow.load_recorded_calls(db_session, "run-1")
    assert [(c.args["q"], c.truncated) for c in calls] == [("a", False), ("b", True)]


@pytest.mark.asyncio
async def test_policy_reruns_a_truncated_read_and_replays_a_truncated_write():
    class Tool:
        def __init__(self, read_only):
            self.is_read_only = read_only

        async def check_read_only(self, args):
            return self.is_read_only

    class Toolkit:
        async def get_tool(self, name):
            return {"lookup": Tool(True), "submit": Tool(False)}.get(name)

    policy = shadow.ShadowToolPolicy([
        shadow.RecordedCall("lookup", {"q": "a"}, {"_truncated": True, "_preview": "p"}, truncated=True),
        shadow.RecordedCall("submit", {"x": 1}, {"_truncated": True, "_preview": "done"}, truncated=True),
        shadow.RecordedCall("ask_user_question", {"questions": [{"id": "q"}]}, "选甲"),
    ])
    assert await policy.decide(Toolkit(), "lookup", {"q": "a"}) is None
    replayed = await policy.decide(Toolkit(), "submit", {"x": 1})
    assert "done" in replayed["content"][0]["text"] and replayed["state"] == "success"
    answered = await policy.decide(Toolkit(), "ask_user_question", {"questions": [{"id": "q"}]})
    assert answered["content"][0]["text"] == "选甲"
    assert [c["source"] for c in policy.journal] == ["live", "replayed", "replayed"]
    assert policy.unverifiable == [] and policy.notes


@pytest.mark.asyncio
async def test_policy_never_replays_a_read_of_an_overridden_skill(monkeypatch):
    class Toolkit:
        async def get_tool(self, name):
            return None

    monkeypatch.setattr(shadow, "_skill_dirs", lambda ids: [
        ("demo", "/tmp/hug-skill-draft-x/demo"), ("demo", "/data/skill-store/views/owner/demo")])
    skill_md = {"file_path": "/workspace/skills/demo/SKILL.md"}
    published = {"file_path": "/data/skill-store/views/owner/demo/references/a.md"}
    search = {"pattern": "实有人数", "path": "/data/skill-store/views"}
    other = {"file_path": "/workspace/skills/other/SKILL.md"}
    run_script = {"command": "python /workspace/skills/demo/run.py"}
    policy = shadow.ShadowToolPolicy([
        shadow.RecordedCall("view_text_file", skill_md, "OLD"),
        shadow.RecordedCall("Read", published, "OLD"),
        shadow.RecordedCall("Grep", search, "OLD"),
        shadow.RecordedCall("view_text_file", other, "OTHER"),
        shadow.RecordedCall("Bash", run_script, "old script output"),
    ], overridden_skills=["demo"])

    assert await policy.decide(Toolkit(), "view_text_file", skill_md) is None
    assert await policy.decide(Toolkit(), "Read", published) is None
    assert await policy.decide(Toolkit(), "Grep", search) is None
    assert (await policy.decide(Toolkit(), "view_text_file", other))["content"][0]["text"] == "OTHER"
    replayed = await policy.decide(Toolkit(), "Bash", run_script)
    assert replayed["content"][0]["text"] == "old script output"
    assert [c["source"] for c in policy.journal] == ["live", "live", "live", "replayed", "replayed"]
    assert policy.journal[0]["skill_override"] == "demo"
    assert any("demo" in note for note in policy.notes)

    # Without an override the same recorded read is replayed.
    plain = shadow.ShadowToolPolicy([shadow.RecordedCall("view_text_file", skill_md, "OLD")])
    assert (await plain.decide(Toolkit(), "view_text_file", skill_md))["content"][0]["text"] == "OLD"
