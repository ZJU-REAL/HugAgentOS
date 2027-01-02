"""An obsolete executor cannot overwrite an adopted or terminal run."""

import asyncio
from types import SimpleNamespace

import pytest
from core.foundation.infra import ephemeral
from features.automation.models import ScheduledTaskRun
from features.automation.runs import AutomationRunRepository
from features.automation.service import AutomationService
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from tests.db_support import share_factory
from tests.features.automation.run_fixtures import running_run


@pytest.fixture
def factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'ownership.sqlite'}")
    ScheduledTaskRun.__table__.create(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()


@pytest.fixture
def lease_state(factory, monkeypatch):
    """Recovery reads running rows from its own session; of the task it only needs the owner."""
    share_factory(monkeypatch, factory)
    monkeypatch.setattr(
        AutomationService, "get_task_by_id", lambda *a: SimpleNamespace(user_id="u")
    )
    state = ephemeral.LocalEphemeralState()
    monkeypatch.setattr(ephemeral, "get_ephemeral_state", lambda: state)
    return state


def test_takeover_rejects_old_completion_and_terminal_rewrites(factory):
    with factory() as db:
        repository = AutomationRunRepository(db)
        run_id = running_run(db, "task", "old").run_id
        assert repository.claim(run_id, "new", expected_token="old")
        assert repository.complete(run_id, lease_token="old", status="failed") is None
        completed = repository.complete(
            run_id, lease_token="new", status="success", result_summary="accepted"
        )
        assert completed.status == "success"
        assert repository.complete(run_id, lease_token="new", status="failed") is None
        assert not repository.claim(run_id, "third", expected_token="new")
        db.expire_all()
        assert db.get(ScheduledTaskRun, run_id).result_summary == "accepted"










async def test_obsolete_observer_does_not_cancel_adopted_child(factory, monkeypatch):
    from orchestration.automations import automation_conversation as conversation

    with factory() as db:
        run_id = running_run(db, "task", "old").run_id
    monkeypatch.setattr(conversation.db_engine, "SessionLocal", factory)
    entered = asyncio.Event()
    cancelled = []

    def get_run(_):
        entered.set()
        return SimpleNamespace(status="running")

    async def cancel_run(*args, **kwargs):
        cancelled.append(args)

    monkeypatch.setattr(conversation.control, "get_run", get_run)
    monkeypatch.setattr(conversation.control, "cancel_run", cancel_run)
    child = SimpleNamespace(run_id="child", chat_id="chat", user_id="user")
    observer = asyncio.create_task(
        conversation._wait(child, automation_run_id=run_id, lease_token="old")
    )
    await entered.wait()
    with factory() as db:
        assert AutomationRunRepository(db).claim(run_id, "new", expected_token="old")
    observer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await observer
    assert cancelled == []


async def test_expired_recovery_claimant_leaves_new_ownership_untouched(factory, lease_state):
    from orchestration.automations.automation_recovery import recover_task
    from orchestration.automations.automation_scheduler import AutomationScheduler

    with factory() as db:
        run_id = running_run(db, "task", "original").run_id
    scheduler = AutomationScheduler()
    assert await scheduler._acquire_lock("task")
    lease = scheduler._leases["task"]
    await lease_state.put(lease.key, "new", ttl=60)
    await recover_task(scheduler, "task")
    with factory() as db:
        assert db.get(ScheduledTaskRun, run_id).lease_token == "original"
    await scheduler._release_lock("task")
    assert await lease_state.get(lease.key) == "new"


async def test_recovery_stops_before_claiming_next_run_after_lease_loss(
    factory, lease_state, monkeypatch
):
    from orchestration.automations import automation_dispatch, automation_recovery
    from orchestration.automations.automation_scheduler import AutomationScheduler

    with factory() as db:
        for i in range(2):
            run = running_run(db, "task", "original")
            run.chat_id = f"chat-{i}"
            db.commit()
    scheduler = AutomationScheduler()
    assert await scheduler._acquire_lock("task")
    lease = scheduler._leases["task"]
    calls = []
    adopted = []

    async def resume(*args, run_id, **kwargs):
        calls.append(run_id)
        await lease_state.put(lease.key, "replacement", ttl=60)
        with factory() as db:
            other = (
                db.query(ScheduledTaskRun).filter(ScheduledTaskRun.run_id != run_id).one()
            )
            adopted.append(other.run_id)
            assert AutomationRunRepository(db).claim(
                other.run_id, "replacement", expected_token="original"
            )

    monkeypatch.setattr(automation_dispatch, "execute_task", resume)
    await automation_recovery.recover_task(scheduler, "task")
    assert len(calls) == 1
    with factory() as db:
        assert db.get(ScheduledTaskRun, adopted[0]).lease_token == "replacement"
    await scheduler._release_lock("task")


async def test_recovery_reloads_child_link_created_before_claim(factory, lease_state, monkeypatch):
    from orchestration.automations import automation_dispatch, automation_recovery
    from orchestration.automations.automation_scheduler import AutomationScheduler

    with factory() as db:
        run_id = running_run(db, "task", "original").run_id
    original_claim = AutomationRunRepository.claim

    def link_then_claim(self, run_id, token, *, expected_token):
        with factory() as old_worker:
            row = old_worker.get(ScheduledTaskRun, run_id)
            assert row.lease_token == "original"
            row.chat_id = "late-child"
            old_worker.commit()
        return original_claim(self, run_id, token, expected_token=expected_token)

    resumed = []

    async def resume(*args, run_id, **kwargs):
        resumed.append(run_id)

    monkeypatch.setattr(AutomationRunRepository, "claim", link_then_claim)
    monkeypatch.setattr(automation_dispatch, "execute_task", resume)
    scheduler = AutomationScheduler()
    assert await scheduler._acquire_lock("task")
    await automation_recovery.recover_task(scheduler, "task")
    assert resumed == [run_id]
    with factory() as db:
        assert db.get(ScheduledTaskRun, run_id).status == "running"
        assert db.get(ScheduledTaskRun, run_id).chat_id == "late-child"
    await scheduler._release_lock("task")
