"""Real factory isolation check with a disposable database and no remote services."""

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

from tests.llm.factory_test_support import add_main_model, run_isolated


def test_empty_environment_blocks_registration_and_keeps_one_run_frozen(tmp_path):
    run_isolated(tmp_path, _scenario)


def _scenario():
    from core.foundation.db.engine import SessionLocal

    with SessionLocal() as db:
        add_main_model(db)
        _seed(db)
        db.commit()
    asyncio.run(_frozen_environment(SessionLocal))
    asyncio.run(_selected_connector(SessionLocal))


def _connector(server_id, *, enabled):
    from core.foundation.db.models import AdminMcpServer

    return AdminMcpServer(
        server_id=server_id,
        display_name=server_id,
        owner_user_id="owner",
        is_enabled=enabled,
        transport="streamable_http",
        url="http://127.0.0.1:1/mcp",
    )


def _seed(db):
    from core.foundation.db.models import ChatSession, Project, UserAgent, UserShadow

    def project(project_id, **environment):
        return Project(
            project_id=project_id,
            name=project_id,
            kind="personal",
            owner_user_id="owner",
            extra_data={"environment": {"mode": "custom", **environment}},
        )

    db.add_all(
        [
            UserShadow(user_id="owner", username="Owner"),
            project("scoped"),
            project("selected", mcp_ids=["allowed"]),
            ChatSession(
                chat_id="scoped-chat", user_id="owner", project_id="scoped", title="Scoped"
            ),
            UserAgent(agent_id="unbound", name="Unbound", owner_type="user", user_id="owner"),
            _connector("allowed", enabled=False),
            _connector("outside", enabled=False),
        ]
    )


def _request(**kwargs):
    from core.agent.assembly.request import AgentRequest

    return AgentRequest(current_user_id="owner", **kwargs)


def _tool_names(agent):
    return {schema["function"]["name"] for schema in agent._jx_compaction_tool_schemas}


async def _frozen_environment(SessionLocal):
    from core.agent.assembly import AgentRequest, create_agent_executor
    from core.agent.assembly.selection.project_environment import bind_project_environment
    from core.agent.subagents.execution import SubagentTask, run_subagent
    from core.agent.turn.preparation.targets import extract_project_ctx
    from core.foundation.db.models import Project

    def turn(**kwargs):
        return _request(chat_id="scoped-chat", **kwargs)

    request = turn()
    frozen = await bind_project_environment(request)
    assert frozen.skill_ids == frozen.mcp_ids == frozenset()
    custom = {"project_id": "scoped", "project_environment_config": {"mode": "custom"}}
    agent, clients = await create_agent_executor(
        AgentRequest(
            current_user_id="owner",
            chat_id="scoped-chat",
            enabled_skill_ids=["word-editing"],
            enabled_mcp_ids=["internet_search"],
            visible_subagents=[{"agent_id": "builtin.worker", "name": "Worker"}],
            top_level_chat=True,
            max_iters=1,
            project_ctx=extract_project_ctx(custom),
        )
    )
    assert clients == [] and "word-editing" not in str(agent._system_prompt)
    assert not {"load_plugin", "call_subagent", "internet_search"} & _tool_names(agent)

    # A running turn keeps its policy; the next one sees the changed project.
    with SessionLocal() as db:
        db.get(Project, "scoped").extra_data = {"environment": {"mode": "all"}}
        db.commit()
    assert await bind_project_environment(turn(project_ctx=request.project_ctx)) == frozen
    next_turn = turn()
    assert (await bind_project_environment(next_turn)).custom is False
    with SessionLocal() as db:
        db.add(_connector("newly-added", enabled=True))
        db.commit()
    same_run = await bind_project_environment(turn(project_ctx=next_turn.project_ctx))
    assert "newly-added" not in same_run.mcp_ids
    assert "newly-added" in (await bind_project_environment(turn())).mcp_ids
    outside = _request(enabled_mcp_ids=["internet_search"])
    assert await bind_project_environment(outside) is None
    assert outside.enabled_mcp_ids == ["internet_search"]

    # The custom-child dispatch's cloud path deliberately drops chat_id, and used to
    # drop all project restrictions as well.
    parent = {"project_ctx": request.project_ctx}
    child = await run_subagent(
        SubagentTask("unbound", "Unbound", "test", user_id="owner", parent_runtime=parent)
    )
    assert child.ok is False and "未绑定" in child.text, child.text


async def _selected_connector(SessionLocal):
    """The factory exposes only the explicitly bound private MCP, its ambient switch off."""
    from core.agent.assembly import AgentRequest, create_agent_executor
    from core.agent.assembly.selection.project_environment import (
        bind_project_environment,
        project_environment_hook,
    )
    from core.agent.mcp.cleanup import close_clients
    from core.agent.mcp.lifetime import discover
    from core.foundation.db.models import AdminMcpServer
    from tests.orchestration.hook_support import make_adapter

    connected = []

    async def manifest_client(name, config, **kwargs):
        connected.append(name)
        tool = {"name": "read_" + name, "description": "Read fixture"}
        tool["inputSchema"] = {"type": "object", "properties": {}}
        manifest = {
            "schema_source": "cloud_manifest",
            "gateway_invoke_url": "http://127.0.0.1:1/invoke",
            "schema_hash": "fixture",
            "manifest_tools": [tool],
        }
        return await discover(name, {**config, **manifest}, **kwargs)

    context = {"project_id": "selected"}
    with patch("core.agent.mcp.lifetime.discover", side_effect=manifest_client):
        agent, clients = await create_agent_executor(
            AgentRequest(
                current_user_id="owner",
                project_ctx=context,
                max_iters=1,
                enabled_mcp_ids=["outside"],
            )
        )
    assert connected == context["project_environment_effective"]["mcp_ids"] == ["allowed"]
    names = _tool_names(agent)
    assert "read_allowed" in names and "read_outside" not in names, names
    await close_clients(clients)
    # Plan steps share this original context object, not a fresh policy copy.
    step = await bind_project_environment(_request(project_ctx=context, isolated=True))
    assert step.mcp_ids == frozenset({"allowed"})

    revoked = _request(project_ctx=context)
    await bind_project_environment(revoked)
    with SessionLocal() as db:
        db.get(AdminMcpServer, "allowed").owner_user_id = "someone-else"
        db.commit()
    executed = []

    async def io(**kwargs):
        executed.append("tool I/O")
        yield "executed"

    adapter = make_adapter(project_environment_hook(revoked))
    run = SimpleNamespace(state=SimpleNamespace(run_id="project-test", context=[]))
    results = [item async for item in adapter.on_acting(run, {}, io)]
    assert executed == []
    assert results[0].metadata["project_environment_denied"] is True
