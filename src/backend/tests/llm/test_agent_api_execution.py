"""Real agent factory and model-wire integration for resource-scoped keys."""

import asyncio
import json
import socket
from types import SimpleNamespace
from unittest.mock import patch

from tests.llm.factory_test_support import add_main_model, add_model, model_server, run_isolated


def test_scoped_factory_executes_bound_model_with_isolated_tools_and_offloader(tmp_path):
    run_isolated(tmp_path, _scenario, SANDBOX_TOOLS_ENABLED="true")


def _scenario():
    connect = socket.socket.connect
    with model_server({"content": "scoped done"}) as (url, requests):
        port = int(url.rsplit(":", 1)[1])

        def local_model_only(sock, address):
            local = not isinstance(address, tuple) or address[:2] == ("127.0.0.1", port)
            assert local, f"Unexpected network request: {address!r}"
            return connect(sock, address)

        with patch.object(socket.socket, "connect", local_model_only):
            asyncio.run(_run(url, requests))


async def _run(url, requests):
    import core.workspace.sandbox
    import core.workspace.sandbox.factory
    from agentscope.message import UserMsg
    from core.agent.assembly import AgentRequest, create_agent_executor
    from core.evolution import runtime_binding
    from core.foundation.db.engine import SessionLocal
    from core.foundation.db.models import ProfileMemory, UserAgent, UserShadow
    from tests.llm.test_agent_api_runtime import scope

    with SessionLocal() as db:
        main_id = add_main_model(db, "owner-main", url)
        child_id = add_model(db, "bound-api-agent", url)
        db.add(UserShadow(user_id="owner", username="Owner"))
        db.add(
            ProfileMemory(
                user_id="owner", workspace_id="default", content_md="OWNER_PRIVATE_MEMORY"
            )
        )
        profile = UserAgent(
            agent_id="agent_123",
            owner_type="user",
            user_id="owner",
            name="Bound API Agent",
            system_prompt="BOUND_AGENT_PROMPT. Reply scoped done.",
            model_provider_id=child_id,
            mcp_server_ids=[],
            skill_ids=[],
            plugin_ids=[],
            kb_ids=[],
            timeout=15,
            max_iters=2,
        )
        db.add(profile)
        db.commit()
        db.refresh(profile)
        db.expunge(profile)

    writes = []

    async def put_file(session_id, path, content, user_id):
        writes.append((session_id, path, content, user_id))

    sandbox = SimpleNamespace(name="opensandbox", runs_on_host=False, put_file=put_file)
    bind_assets = runtime_binding.bind_runtime_assets
    with (
        patch.object(core.workspace.sandbox, "get_sandbox_provider", return_value=sandbox),
        patch.object(core.workspace.sandbox.factory, "get_sandbox_provider", return_value=sandbox),
        patch.object(runtime_binding, "bind_runtime_assets", wraps=bind_assets) as bind,
    ):
        agent, clients = await create_agent_executor(
            AgentRequest(
                user_agent=profile,
                current_user_id="owner",
                chat_id="api_chat",
                agent_api_scope=scope(),
                memory_enabled=True,
                model_provider_id=main_id,
                chat_mode="fast",
                isolated=True,
                max_iters=2,
                project_ctx={"project_name": "OWNER_PRIVATE_PROJECT"},
                visible_subagents=[{"agent_id": "ua_other", "name": "OWNER_OTHER_AGENT"}],
            )
        )
        assert bind.call_args.kwargs["memory_enabled"] is False
        assert agent.state.model_name == "bound-api-agent"
        assert agent.state.model_provider_id == child_id and agent.state.model_pinned is True
        adapters = agent._reply_middlewares
        policies = {spec.name for a in adapters for spec in a.bus.registered_specs()}
        assert "attachment_context" in policies
        # Automatic pinning would bypass the scoped artifact checks.
        assert "finish_pin_guard" not in policies
        tools = [tool["function"] for tool in agent._jx_compaction_tool_schemas]
        schemas = {tool["name"]: tool for tool in tools}
        assert schemas.keys() >= {
            "Bash",
            "write_stdin",
            "sandbox_get_artifact",
            "pin_to_workspace",
            "read_artifact",
        }
        account_tools = {"read_chat", "list_related_chats", "load_plugin", "call_subagent"}
        assert not account_tools & schemas.keys()
        assert not any("myspace" in name.lower() for name in schemas)
        assert "API" in schemas["Bash"]["description"]
        pin = schemas["pin_to_workspace"]["parameters"]["properties"]
        assert "file_ids" in pin and "file_paths" not in pin

        # The offloader the real factory built must use the same API principal.
        overflow = "large scoped tool output " * 5000
        path = await agent.offloader.offload_tool_result("s", SimpleNamespace(output=overflow))
        ids = scope()
        assert writes == [
            (ids["sandbox_session_id"], path, overflow.encode(), ids["sandbox_user_id"])
        ]
        assert "/.offload/" in path

        result = await agent.reply(UserMsg(name="user", content="Reply scoped done"))
        for client in clients:
            await client.close()
    assert result.get_text_content() == "scoped done"
    [wire] = requests
    assert wire["model"] == "bound-api-agent"
    assert wire["chat_template_kwargs"]["enable_thinking"] is False
    prompt = json.dumps(wire["messages"], ensure_ascii=False)
    assert "BOUND_AGENT_PROMPT" in prompt and "OWNER_" not in prompt
    assert {tool["function"]["name"] for tool in wire["tools"]} == set(schemas)
