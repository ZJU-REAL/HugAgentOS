"""Scheduled runs expose the same live conversation boundary as interactive runs."""
from tests.orchestration.automation_test_support import execute_queued
from core.chat.projection.storage import chat_projection_codec

import asyncio

import core.agent.turn.main_turn as runner
import core.chat.compaction.post_turn as compaction
import core.chat.suggestions.after_turn as followups
import core.foundation.db.engine as db_engine
import core.runs.events.store as store
import core.runs.events.store as run_event_stream
from core.runs import control
import pytest
from core.foundation.db.engine import Base
from features.automation.service import AutomationService
from core.chat.service import ChatService
from orchestration.automations.automation_scheduler import AutomationScheduler
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def live_env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'live.sqlite'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr("core.foundation.db.engine.SessionLocal", factory)
    monkeypatch.setattr(db_engine, "SessionLocal", factory)
    monkeypatch.setattr('core.chat.steering.service.SessionLocal', factory)
    monkeypatch.setattr(followups, "spawn_suggestions", lambda **kw: None)
    monkeypatch.setattr(compaction, "spawn_prewarm", lambda **kw: None)
    stream = run_event_stream.LocalRunEventStream(chat_projection_codec())
    monkeypatch.setattr(store, "get_run_event_stream", lambda: stream)
    monkeypatch.setattr(
        'core.models.selection.resolve_effective_chat_model_name', lambda: "test-model"
    )
    monkeypatch.setattr(
        'core.ontology.enforcement.runtime_policy.build_user_ontology_runtime', lambda **kw: (False, {})
    )
    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: False)
    from core.foundation.infra import ephemeral

    state = ephemeral.LocalEphemeralState()
    monkeypatch.setattr(ephemeral, "get_ephemeral_state", lambda: state)
    monkeypatch.setattr(
        'core.capabilities.catalog.resolver.resolve_all_runtime_enabled', lambda *args: ([], [], [])
    )
    monkeypatch.setattr("core.chat.context.resolve_all_runtime_enabled", lambda *args: ([], [], []))
    async def no_delivery(*args):
        return None

    monkeypatch.setattr("orchestration.automations.automation_delivery.deliver_result", no_delivery)
    with factory() as db:
        task = AutomationService(db).create_task(
            user_id="owner",
            name="Daily report",
            task_type="prompt",
            prompt="Research",
            cron_expression="0 18 * * *",
        )
        task_id = task.task_id
    yield factory, stream, task_id
    engine.dispose()


@pytest.mark.asyncio
async def test_running_scheduled_conversation_can_replay_progress_and_be_stopped(
    live_env, monkeypatch
):
    factory, stream, task_id = live_env
    entered, release = asyncio.Event(), asyncio.Event()

    async def workflow(**kwargs):
        yield {"type": "content", "delta": "Researching"}
        entered.set()
        await release.wait()
        yield {"type": "content", "delta": " complete"}
        yield {"type": "meta", "usage": {"total_tokens": 2}}

    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)
    monkeypatch.setattr('core.agent.turn.main_turn.astream_chat_workflow', workflow)
    scheduler = AutomationScheduler()
    executing = asyncio.create_task(execute_queued(scheduler, task_id, "owner"))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        with factory() as db:
            history = AutomationService(db).get_task_runs(task_id, "owner")
            assert history[0].chat_id, "Running task must link its conversation immediately"
            chat_id = history[0].chat_id
        active = control.get_active_run_for_chat(chat_id, "owner")
        assert active is not None, "Running automation must be discoverable by normal chat recovery"
        assert control.get_active_run_for_chat(chat_id, "other") is None
        events = await stream.read(active.run_id)
        assert any(event.get("delta") == "Researching" for _, event in events)
        assert await stream.read(active.run_id) == events, "Navigation/refresh can replay progress"
        with pytest.raises(control.ChatRunPermissionDenied):
            await control.cancel_run(active.run_id, user_id="other")
        await control.cancel_run(active.run_id, user_id="owner")
        await asyncio.wait_for(executing, 5)
        with factory() as db:
            service = AutomationService(db)
            run = service.get_task_runs(task_id, "owner")[0]
            assert run.status != "running"
            assert run.chat_id == chat_id
            assert service.get_task(task_id, "owner").consecutive_failures == 0
    finally:
        release.set()
        if not executing.done():
            await asyncio.wait_for(executing, 5)


@pytest.mark.asyncio
async def test_scheduled_prompt_accepts_instruction_and_delivers_final_segment(
    live_env, monkeypatch
):
    factory, stream, task_id = live_env
    from core.chat.steering.service import put_pending_steer, take_pending_steer

    entered, release = asyncio.Event(), asyncio.Event()

    async def workflow(*, context, **kwargs):
        yield {"type": "content", "delta": "Original draft"}
        entered.set()
        await release.wait()
        steer = await take_pending_steer(context["run_id"])
        assert steer["message"] == "Focus on risks"
        yield {"type": "steer_applied", **steer}
        yield {"type": "content", "delta": "Revised risk report"}
        yield {"type": "meta", "usage": {"total_tokens": 5}}

    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)
    scheduler = AutomationScheduler()
    notices = []

    async def notify(*args):
        notices.append(args)

    monkeypatch.setattr("orchestration.automations.automation_delivery.deliver_result", notify)
    executing = asyncio.create_task(execute_queued(scheduler, task_id, "owner"))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        with factory() as db:
            chat_id = AutomationService(db).get_task_runs(task_id, "owner")[0].chat_id
        active = control.get_active_run_for_chat(chat_id, "owner")
        accepted = await put_pending_steer(
            active.run_id,
            {
                "chat_id": chat_id,
                "user_id": "owner",
                "steer_id": "instruction-1",
                "message": "Focus on risks",
            },
        )
        assert accepted["status"] == "accepted"
        release.set()
        await asyncio.wait_for(executing, 5)
        with factory() as db:
            run = AutomationService(db).get_task_runs(task_id, "owner")[0]
            assert run.status == "success"
            assert run.result_summary == "Revised risk report"
            history, _, _ = ChatService(db).list_messages(chat_id, "owner")
            assert any(row.content == "Focus on risks" for row in history)
        assert notices[0][2] == "Revised risk report"
    finally:
        release.set()
        if not executing.done():
            await asyncio.wait_for(executing, 5)


@pytest.mark.asyncio
async def test_scheduler_shutdown_and_admission_failure_release_locks(live_env, monkeypatch):
    _, _, task_id = live_env
    scheduler = AutomationScheduler()
    await scheduler.start()
    await scheduler.stop()
    assert not scheduler._running
    released = []

    original_unlock = scheduler._release_lock

    async def unlock(task_id):
        released.append(task_id)
        await original_unlock(task_id)

    monkeypatch.setattr(scheduler, "_release_lock", unlock)

    def fail(*args, **kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr("features.automation.admission.admit", fail)
    with pytest.raises(RuntimeError, match="database unavailable"):
        await execute_queued(scheduler, task_id, "owner")
    assert released == []
    assert not scheduler._leases
