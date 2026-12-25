"""Computer contention defers work without asking its owner to retry."""
import json

import pytest
from core.infra import ephemeral
from tests.personal_agent_db_support import patch_pa_db
from tests.test_personal_agent import personal_agent_on, sessions, start_run  # noqa: F401
from tests.test_personal_agent_worker import world  # noqa: F401
from personal_agent.computer import computer_wait
from personal_agent.context import AgentContext
from personal_agent.models import PersonalWorkItem
from tests.test_personal_agent_worker import launched


@pytest.fixture
def state(sessions, monkeypatch):
    """The desktop locks, on a test-local store."""
    state = ephemeral.LocalEphemeralState()
    patch_pa_db(monkeypatch, sessions, computer_wait)
    monkeypatch.setattr(computer_wait, "get_ephemeral_state", lambda: state)
    return state


def parked(sessions, status, checkpoint, reason=None):
    """A desktop task that stopped with status."""
    with sessions() as db:
        task_id = AgentContext(db, "owner").tasks.submit("Use desktop", "busy")["id"]
        row = db.get(PersonalWorkItem, task_id)
        row.status, row.waiting_reason, row.checkpoint = status, reason, checkpoint
        db.commit()
    return task_id


async def test_busy_desktop_resumes_after_release_and_survives_worker_restart(sessions, state):
    task_id = parked(sessions, "computer_wait", {"computer_wait": "pa:desktop:test"})
    with sessions() as db:
        [task] = AgentContext(db, "owner").tasks.list()
        assert task["status"] == "queued"
        assert task["waiting_reason"] is None
    await state.hold("pa:desktop:test", "human", ttl=45)
    await computer_wait.resume_available()
    with sessions() as db:
        assert db.get(PersonalWorkItem, task_id).status == "computer_wait"
    await state.release("pa:desktop:test", "human")
    await computer_wait.resume_available()
    with sessions() as db:
        row = db.get(PersonalWorkItem, task_id)
        assert row.status == "queued"
        assert "computer_wait" not in row.checkpoint


@pytest.mark.parametrize("status,receipt,pending", [
    ("waiting", {}, {}), ("cancelled", {}, {}), ("computer_wait", {"status": "uncertain"}, {}),
    ("computer_wait", {}, {"pending_approval": {"id": "approval"}})])
async def test_auto_resume_never_overrides_user_pause_or_unknown_effect(sessions, state, status, receipt, pending):
    task_id = parked(sessions, status, {"computer_wait": "pa:desktop:test", "action_receipts": {"a": receipt}, **pending})
    await computer_wait.resume_available()
    with sessions() as db:
        assert db.get(PersonalWorkItem, task_id).status != "queued"


async def test_action_not_dispatched_or_marked_unknown_while_desktop_busy(sessions, state, monkeypatch):
    from personal_agent.computer import computer
    from personal_agent.tools import task_files, tools
    from personal_agent.tasks import approvals
    from personal_agent.tasks.execution import current_execution
    current_execution.set(None)
    monkeypatch.setattr(ephemeral, "get_ephemeral_state", lambda: state)
    patch_pa_db(monkeypatch, sessions, tools, task_files, approvals)
    monkeypatch.setattr(computer, "LOCK_WAIT_ATTEMPTS", 1)
    monkeypatch.setattr(computer, "LOCK_POLL_SECONDS", 0)
    calls = []
    async def driver(*args):
        calls.append(args)
        return {"status": "input_executed"}
    monkeypatch.setattr(computer, "cloud_driver", driver)
    with sessions() as db:
        svc = AgentContext(db, "owner")
        svc.identity.configure({"approval_mode": "full"})
        item = svc.tasks.submit("Use desktop", "tool-busy")
        key = "pa:desktop:" + start_run(db, item["id"]).agent_id
    kit = []
    computer.register_computer_tools(kit, item["id"], "owner")
    await computer.remember(item["id"], {"snapshot_id": "screen", "mode": "pixels", "window": "screen"})
    act = lambda: {tool.name: tool._func for tool in kit}["pa_computer_act"]("cloud", [{"type": "key", "key": "enter"}], "screen")
    await state.hold(key, "human", ttl=45)
    result = json.loads((await act()).content[0].text)
    assert result["automatic_retry"] and calls == []
    with sessions() as db:
        row = db.get(PersonalWorkItem, item["id"])
        assert not row.unconfirmed()
        assert computer_wait.park(row)
        db.commit()
    await state.release(key, "human")
    await computer_wait.resume_available()
    with sessions() as db:
        row = db.get(PersonalWorkItem, item["id"])
        assert row.status == "queued"
        start_run(db, row.id)
    result = json.loads((await act()).content[0].text)
    assert result["status"] == "input_executed" and len(calls) == 1
    assert await state.get(key) is None
    with sessions() as db:
        # The busy mark is cleared by the call that finally got the desktop, and only then.
        assert "computer_wait" not in (db.get(PersonalWorkItem, item["id"]).checkpoint or {})
    assert await state.get(computer_wait.flag(item["id"])) is None


async def test_worker_preserves_unknown_tool_outcome_despite_desktop_wait(sessions, world):
    from core.chat.sequencer import ChatSequencer
    from core.db.models import ChatRun
    task_id, asg_id, run_id = await launched(world, "Use tools", "unknown")
    with sessions() as db:
        db.get(PersonalWorkItem, task_id).checkpoint = {"computer_wait": "pa:desktop:test"}
        # Core pauses the run when a tool's external outcome is unknown.
        ChatSequencer(db).release_writer(run_id, terminal_status="completed")
        db.get(ChatRun, run_id).status = "needs_attention"
        db.commit()
    await world.executor.step(asg_id)
    with sessions() as db:
        row = db.get(PersonalWorkItem, task_id)
        assert row.status == "waiting"
        assert "未知" in row.waiting_reason
