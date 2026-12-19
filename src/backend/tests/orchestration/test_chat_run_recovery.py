"""Behavioral regression coverage."""

from __future__ import annotations

import api.routes.v1.chats.run_views as chat_run_views
import core.agent_runtime.runner as runner
import core.chat.runtime.admission as admission
import core.chat.runtime.worker as worker
import core.runs.runtime as runtime
import fakeredis.aioredis
import pytest
from agentscope.agent import Agent, ReActConfig
from agentscope.exception import DeveloperOrientedException
from agentscope.message import ToolCallBlock, UserMsg
from agentscope.model import ChatResponse, ChatUsage
from agentscope.permission import PermissionContext, PermissionMode
from agentscope.tool import FunctionTool, Toolkit
from api.routes.v1 import chats as chat_routes
from core.auth.backend import UserContext
from core.db.models import ChatRun, ChatSession
from core.llm.runtime.state import AgentRuntimeState
from core.runs.journal import RunJournal
from core.runs.tool_effects.journal import ToolEffectJournal
from core.runs.tool_effects.recovery import recover_incomplete_tool_effects
from tests.orchestration.conftest import accept_chat_run, start_test_run
from tests.orchestration.hook_support import durable_adapter
from tests.orchestration.recovery_test_support import recovery_env


@pytest.mark.asyncio
async def test_start_run_commits_acceptance_and_snapshot_before_registering_worker(recovery_env, monkeypatch):
    sessions = recovery_env
    observed = {}

    def register(run_id, coro, *, name):
        with sessions() as db:
            row = db.get(ChatRun, run_id)
            observed.update(
                exists=row is not None, status=row.status, phase=row.run_phase,
                snapshot=dict(row.recovery_snapshot or {}), name=name,
            )
        coro.close()

    monkeypatch.setattr(runtime, "register_run_task", register)

    run = await start_test_run(
        admission,
        effective_user_message="hello with context",
        context={"user_id": "user-1", "enabled_mcp_ids": []},
        request_payload={"kind": "chat", "message": "hello"},
    )

    assert (observed["exists"], observed["status"], observed["phase"]) == (True, "pending", "accepted")
    assert observed["snapshot"]["kind"] == "chat"
    args = observed["snapshot"]["worker_args"]
    assert args["session_messages"][-1]["content"] == "hello"
    assert (args["effective_user_message"], args["model_name"]) == ("hello with context", "test-model")
    assert run.run_id.startswith("run_")


def test_active_run_probe_hides_internal_agent_rows(recovery_env):
    sessions = recovery_env
    journal = RunJournal(sessions)
    internal = accept_chat_run(
        sessions, "run-internal-hidden", kind="internal_job_agent", recovery_snapshot={"kind": "internal_job_agent"}
    )
    assert journal.claim(internal.run_id, owner="internal", lease_seconds=60)
    assert runtime.get_active_run_for_chat("chat-1", "user-1") is None

    public = accept_chat_run(sessions, "run-public-visible")
    assert journal.claim(public.run_id, owner="public", lease_seconds=60)
    assert runtime.get_active_run_for_chat("chat-1", "user-1").run_id == public.run_id


def test_list_active_runs_spans_chats_and_hides_background_kinds(recovery_env):
    sessions = recovery_env
    with sessions() as db:
        db.add(ChatSession(chat_id="chat-2", user_id="user-1", title="second"))
        db.add(ChatSession(chat_id="chat-3", user_id="user-2", title="other user"))
        db.commit()

    live_one = accept_chat_run(sessions, "run-live-1", chat_id="chat-1", user_id="user-1")
    live_two = accept_chat_run(sessions, "run-live-2", chat_id="chat-2", user_id="user-1")
    accept_chat_run(sessions, "run-automation", chat_id="chat-2", user_id="user-1", kind="automation_prompt", recovery_snapshot={"kind": "automation_prompt"})
    accept_chat_run(sessions, "run-personal-agent", chat_id="pa_chat_abc", user_id="user-1", kind="personal_agent_turn", recovery_snapshot={"kind": "personal_agent_turn"})
    accept_chat_run(sessions, "run-other-user", chat_id="chat-3", user_id="user-2")

    listed, _ = runtime.list_active_runs_for_user("user-1")
    assert {row.chat_id for row in listed} == {"chat-1", "chat-2"}
    assert "pa_chat_abc" not in runtime.list_active_runs_for_user("user-1", 3600)[1]
    assert {row.run_id for row in listed} == {live_one.run_id, live_two.run_id}

    with sessions() as db:
        db.get(ChatRun, live_one.run_id).status = "completed"
        db.commit()
    assert {row.chat_id for row in runtime.list_active_runs_for_user("user-1")[0]} == {"chat-2"}


def test_active_runs_route_returns_chat_ids_and_outranks_the_detail_route(recovery_env):
    sessions = recovery_env
    live = accept_chat_run(sessions, "run-route-live")

    with sessions() as db:
        response = chat_run_views.list_active_chat_runs(
            user=UserContext(user_id="user-1", user_center_id="center-1", username="tester"), db=db
        )

    assert response["data"]["items"] == [
        {"chat_id": "chat-1", "run_id": live.run_id, "status": "pending", "started_at": None}
    ]
    paths = [route.path for route in chat_routes.router.routes]
    assert paths.index("/v1/chats/active-runs") < paths.index("/v1/chats/{chat_id}")


def test_active_runs_route_reports_recent_chats_whose_run_already_ended(recovery_env):
    sessions = recovery_env
    for run_id, chat_id, user_id, kind in (
        ("run-short", "chat-short", "user-1", "chat"),
        ("run-automation-recent", "chat-automation", "user-1", "automation_prompt"),
        ("run-foreign", "chat-foreign", "user-2", "chat"),
    ):
        accept_chat_run(sessions, run_id, chat_id=chat_id, user_id=user_id, kind=kind)
    with sessions() as db:
        db.get(ChatRun, "run-short").status = "completed"
        db.commit()
    user = UserContext(user_id="user-1", user_center_id="center-1", username="tester")

    with sessions() as db:
        plain = chat_run_views.list_active_chat_runs(user=user, db=db)
        recent = chat_run_views.list_active_chat_runs(user=user, db=db, recent_seconds=60)

    assert plain["data"]["recent_chat_ids"] == []
    assert recent["data"]["items"] == []
    assert recent["data"]["recent_chat_ids"] == ["chat-short"]


@pytest.mark.asyncio
async def test_public_worker_keeps_ambiguous_agent_tool_call_recoverable(recovery_env, monkeypatch):
    sessions = recovery_env
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr("core.runs.events.store.get_redis", lambda **_: redis)
    row = accept_chat_run(sessions, "run-agent-timeout")

    async def exploding_probe(value: int):
        """Simulate an adapter that never produces a ToolResponse."""
        del value
        raise DeveloperOrientedException("adapter response was lost")

    class ToolModel:
        from agentscope.formatter import OpenAIChatFormatter
        formatter = OpenAIChatFormatter()
        model = "ambiguous-tool"
        context_size = 32768

        async def __call__(self, messages, tools=None, **_kwargs):
            del messages, tools
            return ChatResponse(
                content=[ToolCallBlock(id="ambiguous-provider-call", name="exploding_probe", input='{"value":1}')],
                is_last=False,
                usage=ChatUsage(input_tokens=1, output_tokens=1, time=0.01),
            )

        async def count_tokens(self, messages, tools=None):
            del messages, tools
            return 1

    async def workflow(*, context, **_kwargs):
        agent = Agent(
            name="worker-public-seam",
            system_prompt="Call the tool.",
            model=ToolModel(),
            toolkit=Toolkit(tools=[FunctionTool(exploding_probe)]),
            middlewares=[durable_adapter(session_factory=sessions)],
            state=AgentRuntimeState(
                run_id=context["run_id"],
                journal_owner=context["journal_owner"],
                permission_context=PermissionContext(mode=PermissionMode.BYPASS),
            ),
            react_config=ReActConfig(max_iters=1),
        )
        await agent.reply(UserMsg(name="user", content="run"))
        if False:
            yield {}

    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)
    await worker._run_workflow(
        run_id=row.run_id, chat_id=row.chat_id, user_id=row.user_id, message_id=row.message_id,
        session_messages=[{"role": "user", "content": "run"}],
        effective_user_message="run", raw_user_message="run",
        context={"user_id": row.user_id}, model_name="test-model",
    )

    with sessions() as db:
        paused = db.get(ChatRun, row.run_id)
        assert (paused.status, paused.run_phase) == ("needs_attention", "needs_attention")
    decisions = await recover_incomplete_tool_effects(journal=ToolEffectJournal(sessions))
    assert [item.action for item in decisions] == ["needs_attention"]
