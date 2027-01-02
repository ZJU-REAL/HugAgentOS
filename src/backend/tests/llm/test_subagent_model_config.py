"""Subagent model selection through the configuration API and real executor."""

import asyncio
import os

import pytest
from api.deps import require_system_settings
from api.routes.v1 import models as routes
from core.models import config as model_config
from core.models.config import ModelConfigService
from core.models.repository import create_provider
from sqlalchemy.orm import sessionmaker
from tests.http_support import make_api_client
from tests.llm.factory_test_support import add_main_model, add_model, model_server, run_isolated


def test_admin_assigns_and_clears_one_shared_chat_model_role(db_session, monkeypatch):
    service = ModelConfigService()
    monkeypatch.setattr(ModelConfigService, "_instance", service)
    monkeypatch.setattr(model_config, "SessionLocal", sessionmaker(bind=db_session.get_bind()))
    client = make_api_client(
        routes.router,
        db_session=db_session,
        overrides={require_system_settings: lambda: None},
        monkeypatch=monkeypatch,
    )

    def assigned():
        roles = client.get("/v1/models/roles").json()["data"]
        [role] = [r for r in roles if r["role_key"].startswith("subagent")]
        assert role["role_key"] == "subagent"
        return role["provider_id"]

    def assign(provider_id):
        body = {"provider_id": provider_id}
        return client.put("/v1/models/roles/subagent", json=body).status_code

    embedding = create_provider(
        db_session,
        display_name="embedding",
        provider_type="embedding",
        base_url="https://example.invalid/v1",
        api_key="test-key",
        model_name="embedding",
    )
    assert assign(embedding.provider_id) == 400
    assert assigned() is None and service.resolve("subagent") is None

    child_id = add_model(db_session, "child")
    assert assign(child_id) == 200 and assigned() == child_id
    assert service.resolve("subagent").model_name == "child"
    assert client.delete("/v1/models/roles/subagent").status_code == 200
    assert service.resolve("subagent") is None


@pytest.mark.parametrize(
    "scenario,expected",
    [
        ("inherit_builtin", "user-selected"),
        ("shared_builtin", "shared-child"),
        ("shared_custom", "shared-child"),
        ("disabled", "user-selected"),
        ("individual", "individual-child"),
        ("parameter_failover", ""),
        ("system_default", "system-default"),
    ],
)
def test_real_subagent_reply_uses_configured_or_inherited_model(tmp_path, scenario, expected):
    run_isolated(tmp_path, _scenario, TEST_SCENARIO=scenario, TEST_EXPECTED=expected)


def _scenario():
    failing = os.environ["TEST_SCENARIO"] == "parameter_failover"
    unavailable = ("user-selected",) if failing else ()
    with model_server({"content": "done"}, unavailable=unavailable) as (url, requests):
        asyncio.run(_run(url, requests))


async def _run(url, requests):
    from agentscope.message import UserMsg
    from core.agent.assembly import AgentRequest, create_agent_executor
    from core.agent.subagents.execution import SubagentTask, run_subagent
    from core.capabilities.agents.builtin import (
        build_builtin_runtime_profile,
        get_builtin_subagent,
    )
    from core.foundation.db.engine import SessionLocal
    from core.models.repository import assign_role, update_provider

    scenario, expected = os.environ["TEST_SCENARIO"], os.environ["TEST_EXPECTED"]
    with SessionLocal() as db:
        add_main_model(db, "system-default", url)
        selected = add_model(db, "user-selected", url)
        shared = add_model(db, "shared-child", url)
        individual = add_model(db, "individual-child", url)
        if scenario.startswith("shared") or scenario == "disabled":
            assign_role(db, "subagent", shared)
        if scenario == "disabled":
            update_provider(db, shared, is_active=False)

    profile = build_builtin_runtime_profile(get_builtin_subagent("builtin.worker"))
    if scenario in ("shared_custom", "individual"):
        profile.agent_id = "custom-test-agent"
        profile.model_provider_id = individual
    if scenario == "parameter_failover":
        profile.temperature, profile.max_tokens = 0.25, 500
    parent = {
        "model_provider_id": None if scenario == "system_default" else selected,
        "chat_mode": "fast",
    }
    agent, clients = await create_agent_executor(
        AgentRequest(user_agent=profile, disable_tools=True, isolated=True, max_iters=1, **parent)
    )
    if expected.endswith("-child"):
        # A later change of the chat's model leaves the child's own model alone.
        before = agent.state.model_provider_id
        agent.state.apply_request_context({**parent, "model_name": "user-selected"}, "Reply done")
        assert agent.state.model_provider_id == before
        assert agent.state.model_name != "user-selected"
    result = await agent.reply(UserMsg(name="user", content="Reply done"))
    for client in clients:
        await client.close()
    assert result.get_text_content() == "done"
    assert agent.state.chat_mode == "fast"
    assert scenario == "system_default" or agent.state.model_pinned is True
    assert requests[-1]["chat_template_kwargs"]["enable_thinking"] is False
    if scenario == "parameter_failover":
        assert requests[0]["model"] == "user-selected" != requests[-1]["model"]
        assert {(r["temperature"], r["max_tokens"]) for r in requests} == {(0.25, 500)}
        return
    assert requests[-1]["model"] == expected
    if scenario in ("inherit_builtin", "shared_builtin", "system_default"):
        child = await run_subagent(
            SubagentTask("builtin.worker", "worker", "Reply done", parent_runtime=parent)
        )
        assert child.ok and child.text == "done", child.text
        assert requests[-1]["model"] == expected
        assert requests[-1]["chat_template_kwargs"]["enable_thinking"] is False
