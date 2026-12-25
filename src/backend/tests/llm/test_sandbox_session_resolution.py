from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from core.llm.subagents.execution import run_subagent
from tests.db_support import share_session


@pytest.mark.parametrize("local_project", [False, True])
async def test_custom_subagent_reuses_parent_session(monkeypatch, db_session, local_project):
    from core.db.models import UserAgent, UserShadow

    monkeypatch.setattr("core.config.local_mode.local_mode_enabled", lambda: True)
    share_session(monkeypatch, db_session)
    db_session.add(UserShadow(user_id="user-1", username="u"))
    db_session.add(
        UserAgent(agent_id="custom-1", owner_type="user", user_id="user-1", name="Custom")
    )
    db_session.commit()
    reply = SimpleNamespace(get_text_content=lambda: "done")
    agent = SimpleNamespace(state=SimpleNamespace(context=[]), reply=AsyncMock(return_value=reply))
    create = AsyncMock(return_value=(agent, []))
    monkeypatch.setattr("core.llm.factory.create_agent_executor", create)
    inherited = {
        "sandbox_session_id": "chat-sandbox-1",
        "run_id": "root-run",
        "journal_owner": "ledger-owner",
        "capability_scope": "child-scope",
    }
    project = {
        "project_id": "p",
        "project_is_local": local_project,
        "project_local_path": "/tmp/project",
        "project_name": "Example",
    }
    ok, text, _pinned, _messages = await run_subagent(
        "custom-1",
        "Custom",
        "do work",
        "",
        "user-1",
        parent_runtime={**inherited, "chat_id": "chat-1", "project_ctx": project},
    )
    assert (ok, text) == (True, "done")
    created = create.await_args.kwargs
    assert {key: created[key] for key in inherited} == inherited
    assert created["project_ctx"] == (project if local_project else None)
