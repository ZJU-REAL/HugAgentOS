"""API and evaluation runs drop the caller's project, memory and special chat modes."""

import hashlib

from core.agent.api_access.scope import apply_api_scope
from features.evaluation.runtime.runtime import apply_evaluation_scope


def test_scoped_runs_drop_project_memory_and_chat_modes():
    sandbox = "api_" + hashlib.sha256(b"key:api-chat").hexdigest()[:40]
    common = {
        "user_id": "owner",
        "project_id": "private",
        "memory_enabled": True,
        "plan_chat": True,
        "workflow_chat": True,
        "site_chat": True,
    }
    scope = {
        "version": 1,
        "owner_user_id": "owner",
        "api_key_id": "key",
        "agent_id": "agent",
        "chat_id": "api-chat",
        "sandbox_user_id": "api_key",
        "sandbox_session_id": sandbox,
    }
    api = apply_api_scope(
        {**common, "chat_id": "api-chat", "agent_id": "agent", "agent_api_scope": scope}
    )
    evaluation = apply_evaluation_scope({**common, "chat_id": "eval_" + "a" * 32})
    for value in (api, evaluation):
        assert value["project_id"] is None
        for flag in ("memory_enabled", "plan_chat", "workflow_chat", "site_chat"):
            assert value[flag] is False, flag
