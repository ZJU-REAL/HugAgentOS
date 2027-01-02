"""Full production factory -> HTTP model -> SDK2 server -> final model reply."""

import asyncio
import json

from tests.llm.factory_test_support import add_main_model, model_server, run_isolated


def test_production_factory_calls_real_mcp_and_returns_final_reply(tmp_path):
    run_isolated(tmp_path, _scenario)


def _scenario():
    call = {"name": "probe", "arguments": '{"item":7}'}
    tool_calls = [{"index": 0, "id": "probe-call", "type": "function", "function": call}]
    reply = {"content": "verified completed-7"}
    with model_server({"tool_calls": tool_calls}, reply) as (model_url, requests):
        asyncio.run(_run(model_url, requests))


async def _run(model_url, requests):
    from agentscope.message import UserMsg
    from core.agent.assembly import AgentRequest, create_agent_executor
    from core.agent.mcp.chat_sessions import close_chat
    from core.agent.mcp.cleanup import close_clients
    from core.foundation.db.engine import SessionLocal
    from core.foundation.db.models import AdminMcpServer, ChatSession, Project, UserShadow
    from core.runs.journal.run_journal import RunJournal
    from tests.llm.mcp_test_support import probe_server

    async with probe_server() as (url, calls):
        environment = {"mode": "custom", "mcp_ids": ["probe-server"]}
        owner = {"owner_user_id": "owner"}
        with SessionLocal() as db:
            add_main_model(db, "fixture", model_url)
            db.add_all(
                [
                    UserShadow(user_id="owner", username="Owner"),
                    Project(
                        project_id="e2e",
                        name="E2E",
                        kind="personal",
                        extra_data={"environment": environment},
                        **owner,
                    ),
                    ChatSession(chat_id="e2e-chat", user_id="owner", project_id="e2e", title="E2E"),
                    AdminMcpServer(
                        server_id="probe-server",
                        display_name="Probe",
                        is_enabled=True,
                        transport="streamable_http",
                        url=url,
                        **owner,
                    ),
                ]
            )
            db.commit()
        journal = RunJournal(SessionLocal)
        journal.accept(
            run_id="e2e-run",
            message_id="e2e-msg",
            chat_id="e2e-chat",
            user_id="owner",
            request_payload={"kind": "chat"},
            recovery_snapshot={"kind": "chat", "worker_args": {}},
        )
        assert journal.claim("e2e-run", owner="e2e-worker", lease_seconds=300)
        agent, resources = await create_agent_executor(
            AgentRequest(
                current_user_id="owner",
                chat_id="e2e-chat",
                project_ctx={"project_id": "e2e"},
                enabled_mcp_ids=["probe-server"],
                max_iters=3,
            )
        )
        agent.state.run_id = "e2e-run"
        agent.state.journal_owner = "e2e-worker"
        try:
            result = await agent.reply(UserMsg(name="user", content="Call probe with item 7."))
            assert list(calls) == [7] and len(resources) == 1
            assert len(requests) == 2 and "completed-7" in json.dumps(requests[1])
            assert "verified completed-7" in str(result)
        finally:
            await close_clients(resources)
        # The run is done with its sessions; the chat keeps them for its next turn ...
        assert all(r.closed for r in resources)
        await close_chat()  # ... until shutdown closes them.
        assert all(r.session is None or r.session._owner.done() for r in resources)
