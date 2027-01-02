
import core.chat.worker.launch as runtime_admission
import core.chat.admission.start as admission

"""Scoped admission must not interpret account-wide delegation commands."""

import core.chat.admission.agent_targets as chat_agent_targets
import core.chat.admission.request_context as chat_request_context
import core.chat.admission.session_context as chat_session_context
import pytest
from core.chat.schemas import ChatRequest
from core.foundation.db.models import ChatRun, UserAgent
from core.foundation.auth.scoped_access import agent_api as agent_api_service
from sqlalchemy.orm import sessionmaker
from tests.api.test_agent_api_scope import _key, _user, db
from tests.api.test_agent_response_admission import _patch_common_chat_route
from tests.db_support import share_factory


@pytest.mark.asyncio
@pytest.mark.parametrize("stream,agent_enabled", [(False, True), (True, False)])
async def test_scope_preserves_message_and_never_enumerates_other_agents(
    db, monkeypatch, stream, agent_enabled
):
    db.get(UserAgent, "ua_one").is_enabled = agent_enabled
    db.commit()
    key, _ = _key(db)
    _patch_common_chat_route(monkeypatch)
    share_factory(monkeypatch, sessionmaker(bind=db.bind))
    monkeypatch.setattr(chat_session_context, "load_accepted_messages", lambda *_: [])

    def forbidden_resolution(*args, **kwargs):
        raise AssertionError("Scoped requests must not resolve owner-wide agent commands")

    async def preferences(*args):
        enabled = {"memory_enabled": True, "memory_write_enabled": True, "ontology_enabled": True}
        return (["owner-skill"], ["other-agent"], ["owner-mcp"]), enabled

    context_args, captured = [], {}

    def context(*args, **kwargs):
        context_args.append(args[5])
        return {"user_id": "owner", "chat_id": "api-chat", "agent_id": key.agent_id}

    async def start(run, turn_input):
        captured.update(vars(turn_input), payload=dict(run.request_payload))
        return run

    monkeypatch.setattr(chat_agent_targets, "resolve_chat_agent_targets", forbidden_resolution)
    monkeypatch.setattr("core.chat.admission.start._read_preferences", preferences)
    monkeypatch.setattr(chat_request_context, "build_ctx", context)
    monkeypatch.setattr(runtime_admission, "start_run", start)
    message = "调用「Two」子智能体：原样保留的内容"
    result = await admission.start_response_run(
        ChatRequest(chat_id="api-chat", message=message, stream=stream, agent_id="ua_one"),
        _user(key),
    )
    assert captured["effective_user_message"] == captured["raw_user_message"] == message
    assert "explicit_subagent_command" not in captured["context"] | captured["payload"]
    scope = captured["context"]["agent_api_scope"]
    assert scope["agent_id"] == "ua_one"
    for option in ("memory_enabled", "memory_write_enabled", "ontology_enabled"):
        assert getattr(context_args[0], option) is False
    assert db.get(ChatRun, result.run_id).request_payload["agent_api_scope"] == scope
    logs, total = agent_api_service.list_agent_api_calls(db, "owner", "ua_one")
    assert total == 1 and logs[0]["run_id"] == result.run_id
    assert logs[0]["http_status"] == (200 if stream else None)
