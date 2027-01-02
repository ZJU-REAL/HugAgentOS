from core.chat.projection.storage import chat_projection_codec
from features.desktop.bridge import client_state as bridge_client_state
from features.desktop.capabilities import skills_state

import core.agent.turn.main_turn as runner
import core.runs.events.store as store
import orchestration.loops.admission as loops_admission
import pytest
from core.foundation.db.engine import Base
from core.foundation.db.models import Project
from features.automation.service import AutomationService
from sqlalchemy import create_engine
from tests.db_support import session_factory, share_factory
from tests.run_support import launch_unsequenced_run


async def _authorize():
    return None


@pytest.fixture
def local_project(tmp_path, monkeypatch):
    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: True)
    monkeypatch.setenv("SCRIPT_RUNNER_WORKSPACE", str(tmp_path / "workspace"))
    (tmp_path / "AGENTS.md").write_text("Summarize changes", encoding="utf-8")
    engine = create_engine(f"sqlite:///{tmp_path / 'local.sqlite'}")
    Base.metadata.create_all(engine)
    factory = session_factory(engine)
    share_factory(monkeypatch, factory)
    with factory() as db:
        db.add(Project(project_id="local-project", owner_user_id="owner", kind="local",
                       name="Reports", instructions="Summarize changes",
                       extra_data={"local": {"path": str(tmp_path), "slug": "reports"}}))
        db.commit()
    yield factory, tmp_path
    engine.dispose()


@pytest.fixture
def desktop_identity(local_project, monkeypatch):
    import base64
    import json
    import time

    from features.desktop.capabilities import registry
    from core.foundation.db.models import UserShadow

    factory, _ = local_project
    monkeypatch.setattr(registry, "SessionLocal", factory)
    monkeypatch.setattr(skills_state, 'shadow_user_ids', {})
    monkeypatch.setattr(bridge_client_state, 'state_loaded', True)
    monkeypatch.setattr(bridge_client_state, 'state', None)
    with factory() as db:
        db.add(UserShadow(user_id="owner", username="Alice",
                          user_center_id="cloud:example.com:443:account-a"))
        db.add(UserShadow(user_id="other", username="Bob",
                          user_center_id="cloud:example.com:443:account-b"))
        db.commit()

    def switch(account="account-a", subject="cloud-owner", cloud_base="https://example.com"):
        claims = base64.urlsafe_b64encode(json.dumps(
            {"u": subject, "c": account, "d": "test-device", "a": 1}
        ).encode()).decode().rstrip("=")
        bridge_client_state.state = {"cloud_base": cloud_base, "token": f"dcap2.{claims}.fixture",
                         "expires_at": time.time() + 600}
    switch()
    return switch

def test_local_task_captures_project_and_revalidates_binding(local_project, monkeypatch):
    from features.automation.execution import task_execution_context
    factory, path = local_project
    with factory() as db:
        service = AutomationService(db)
        task = service.create_task(user_id="owner", task_type="prompt", prompt="report",
                                   cron_expression="0 18 * * *", execution_location="local",
                                   project_id="local-project")
        brief = service.task_to_dict(task)
        assert brief["execution_location"] == "local"
        assert brief["project_id"] == "local-project"
        assert brief["device_id"] and brief["device_name"]
        context = task_execution_context(db, task)
        assert context["project_id"] == "local-project"
        assert context["project_local_path"] == str(path)
        assert context["project_is_local"] is True
        with pytest.raises(ValueError):
            service.create_task(user_id="other", task_type="prompt", prompt="report",
                                cron_expression="0 18 * * *", execution_location="local",
                                project_id="local-project")
        with pytest.raises(ValueError):
            service.create_task(user_id="owner", task_type="prompt", prompt="report",
                                cron_expression="0 18 * * *", execution_location="cloud",
                                project_id="local-project")
        project = db.get(Project, "local-project")
        project.extra_data = {"local": {"path": str(path / "moved"), "slug": "reports"}}
        db.commit()
        with pytest.raises(ValueError, match="directory|目录"):
            task_execution_context(db, task)






@pytest.mark.asyncio
async def test_scheduler_restores_project_into_real_run_context(local_project, monkeypatch):
    factory, path = local_project
    from features.automation.capabilities import TaskCapabilities
    from orchestration.automations.automation_conversation import execute_prompt
    monkeypatch.setattr('core.models.selection.resolve_effective_chat_model_name', lambda: "test")
    monkeypatch.setattr('core.ontology.enforcement.runtime_policy.build_user_ontology_runtime', lambda **kw: (False, {}))
    captured = []
    async def workflow(**kwargs):
        captured.append(kwargs["context"])
        yield {"type": "content", "delta": "report complete"}
        yield {"type": "meta", "usage": {}}
    monkeypatch.setattr('core.agent.turn.main_turn.astream_chat_workflow', workflow)
    import core.runs.events.store as run_event_stream
    share_factory(monkeypatch, factory)
    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)
    stream = run_event_stream.LocalRunEventStream(chat_projection_codec())
    monkeypatch.setattr(store, "get_run_event_stream", lambda: stream)
    with factory() as db:
        task = AutomationService(db).create_task(
            user_id="owner", task_type="prompt", prompt="summarize project",
            cron_expression="0 18 * * *", execution_location="local", project_id="local-project")
        task_id = task.task_id
    chat_id, result, _ = await execute_prompt(
        user_id="owner", task_name="report", prompt="summarize project", task_id=task_id,
        capabilities=TaskCapabilities(mcp_ids=[], skill_ids=[], kb_ids=[]))
    assert result == "report complete"
    assert captured[0]["project_id"] == "local-project"
    assert captured[0]["project_local_path"] == str(path)
    assert captured[0]["project_instructions"] == "Summarize changes"
    assert captured[0]["run_id"] and captured[0]["journal_owner"]
    from core.foundation.db.models import ChatSession
    with factory() as db:
        assert db.get(ChatSession, chat_id).project_id == "local-project"


def test_public_urls_are_not_host_paths():
    from features.automation.execution import references_host_path
    assert not references_host_path("Summarize https://example.com/news")
    assert references_host_path(r"Read C:\Users\Aaron")
    assert references_host_path("Read /home/aaron/project")


@pytest.fixture
def local_chat(local_project, desktop_identity):
    from core.foundation.db.models import ChatSession
    factory, _ = local_project
    with factory() as db:
        db.add(ChatSession(chat_id="local-chat", user_id="owner",
                           title="report", project_id="local-project"))
        db.commit()
    return desktop_identity


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["switch", "logout", "server", "queued"])
async def test_local_task_rejects_identity_change_before_execution(local_chat, change, monkeypatch):
    import asyncio

    from core.foundation.harness.capability_errors import CloudUnavailable
    from features.automation.tool_routing import local_automation_result
    from extensions.mcp_servers.automation_task_mcp import impl

    async def authorize():
        if change == "switch":
            local_chat("account-b", "cloud-other")
        elif change == "server":
            local_chat(cloud_base="https://other.example.com")
        elif change == "logout":
            bridge_client_state.state = None

    if change == "queued":
        # The account switches after authorization, while the call waits for a thread.
        original = asyncio.to_thread

        async def queued_dispatch(function, *args, **kwargs):
            local_chat("account-b", "cloud-other")
            return await original(function, *args, **kwargs)

        monkeypatch.setattr(asyncio, "to_thread", queued_dispatch)

    with pytest.raises(CloudUnavailable):
        await local_automation_result(
            "automation", "create_scheduled_task",
            {"cron_expression": "0 * * * *", "prompt": "report"},
            {"x-chat-id": "local-chat"}, authorize=authorize)
    assert impl.list_tasks(user_id="owner")["count"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", [
    "create_scheduled_task", "list_scheduled_tasks", "get_scheduled_task",
    "update_scheduled_task", "pause_scheduled_task", "resume_scheduled_task",
    "delete_scheduled_task",
])
@pytest.mark.parametrize("identity", ["other", "missing", "other_server"])
async def test_local_task_tools_reject_unmapped_or_other_account(local_chat, tool, identity):
    from features.automation.tool_routing import local_automation_result
    if identity == "other":
        local_chat("account-b", "cloud-other")
    elif identity == "missing":
        # Even an equal raw subject cannot substitute for an account mapping.
        local_chat("missing-account", "owner")
    else:
        local_chat(cloud_base="https://other.example.com")

    async def authorize():
        pytest.fail("Unrelated account must be rejected before tool authorization")

    with pytest.raises(ValueError, match="账号"):
        await local_automation_result(
            "automation", tool, {"execution_location": "local"},
            {"x-chat-id": "local-chat"}, authorize=authorize)


@pytest.mark.asyncio
async def test_mapped_account_can_manage_local_tasks(local_chat):
    import json

    from features.automation.tool_routing import local_automation_result

    async def call(tool, **arguments):
        result = await local_automation_result(
            "automation", tool, {"execution_location": "local", **arguments},
            {"x-chat-id": "local-chat"}, authorize=_authorize)
        data = json.loads(result.content[0].text)
        assert data["ok"], data
        return data

    created = await call("create_scheduled_task", cron_expression="0 * * * *", prompt="report")
    ref = created["task"]["task_id"]
    assert (await call("list_scheduled_tasks"))["count"] == 1
    assert (await call("get_scheduled_task", task_ref=ref))["task"]["task_id"] == ref
    assert (await call("update_scheduled_task", task_ref=ref, name="updated"))["task"]["name"] == "updated"
    await call("pause_scheduled_task", task_ref=ref)
    await call("resume_scheduled_task", task_ref=ref)
    await call("delete_scheduled_task", task_ref=ref)
    assert (await call("list_scheduled_tasks"))["count"] == 0



@pytest.mark.asyncio
async def test_scheduled_loop_passes_authorized_local_project_to_executor(local_project, monkeypatch):
    import core.runs.events.store as run_event_stream
    from features.automation.loops import LoopService
    from orchestration.automations.automation_conversation import execute_loop
    factory, _ = local_project
    share_factory(monkeypatch, factory)
    monkeypatch.setattr(store, "get_run_event_stream", lambda: run_event_stream.LocalRunEventStream(chat_projection_codec()))
    async def workflow(**kwargs):
        yield {"type": "content", "delta": "Loop report"}
        yield {"type": "meta", "usage": {}}
    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)
    captured = {}
    async def start_loop(**kwargs):
        captured.update(kwargs)
        return await launch_unsequenced_run(chat_id=kwargs["chat_id"], user_id=kwargs["user_id"],
            session_messages=[], effective_user_message="Research", raw_user_message="Research",
            context={"user_id": kwargs["user_id"]}, model_name="test")
    monkeypatch.setattr(loops_admission, "start_autonomous_loop_run", start_loop)
    with factory() as db:
        loop = LoopService(db).create_loop(user_id="owner", title="Research",
            goal_spec={"objective": "Research"}, budget={}, project_id="local-project")
        task = AutomationService(db).create_task(user_id="owner", task_type="loop",
            cron_expression="0 18 * * *", execution_location="local", project_id="local-project",
            metadata={"loop_id": loop.loop_id})
        loop_id, task_id = loop.loop_id, task.task_id
    _, result, _ = await execute_loop(user_id="owner", task_name="Research", loop_id=loop_id, task_id=task_id)
    assert result == "Loop report"
    assert captured["project_id"] == "local-project"
    assert captured["automation_run"] is True
