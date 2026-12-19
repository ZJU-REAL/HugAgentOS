"""End-to-end permission-change handling through the shared interaction store."""
import asyncio
import uuid

import pytest
from core.auth.users import UserService
from core.chat.tool_log import build_interaction_event
from core.llm.tools import confirmation as confirms
from tests.llm.test_shared_human_interactions import pending_on, shared_store  # noqa: F401
from tests.storage.project_fixtures import team  # noqa: F401


@pytest.fixture(autouse=True)
def isolated_local_confirm_state(monkeypatch):
    monkeypatch.setattr(confirms.state.process_state(), "CHATS", {})
    monkeypatch.setattr(confirms.state, "_confirm_enabled", lambda kind: True)


def _gate(path: str, *, chat_id: str = "alice", op: str = "delete", timeout: float = 3, approval_user_id: str | None = "alice"):
    kwargs = {"chat_id": chat_id, "op": op, "logical_path": path, "interactive": True, "timeout": timeout}
    if approval_user_id is not None:
        kwargs["approval_user_id"] = approval_user_id
    return confirms.gate(**kwargs)


def _drain_relayed(chat_id: str):
    queue = confirms.get_ui_queue(chat_id)
    signals = []
    while queue is not None and not queue.empty():
        signals.append(build_interaction_event("file_confirm", queue.get_nowait(), chat_id))
    return signals


async def _cancel_all(*tasks):
    live = [t for t in tasks if t is not None]
    for task in live:
        task.cancel()
    await asyncio.gather(*live, return_exceptions=True)


@pytest.mark.asyncio
async def test_full_setting_releases_waiting_permissions_but_not_questions(team):
    db, _ = team
    permission = asyncio.create_task(_gate("/myspace/a.txt", timeout=5))
    choice = asyncio.create_task(
        confirms.pick(chat_id="alice", question="Choose a design", options=[{"id": "one", "title": "One"}], interactive=True, timeout=5)
    )
    try:
        for _ in range(100):
            pending = await confirms.get_all_pending_shared("alice")
            if len(pending) == 2:
                break
            await asyncio.sleep(0.01)
        assert len(pending) == 2
        UserService(db).update_user_metadata("alice", {"tool_approval_mode": "full"})
        assert await asyncio.wait_for(permission, 2) is None
        assert not choice.done()
    finally:
        await _cancel_all(permission, choice)


@pytest.mark.asyncio
async def test_full_never_publishes_new_permission_dialog(team):
    db, _ = team
    UserService(db).update_user_metadata("alice", {"tool_approval_mode": "full"})
    queue = confirms.get_ui_queue("alice")
    while queue is not None and not queue.empty():
        queue.get_nowait()
    assert await _gate("/myspace/no-dialog.txt", timeout=2) is None
    queue = confirms.get_ui_queue("alice")
    signals = []
    while queue is not None and not queue.empty():
        signals.append(queue.get_nowait())
    assert all(signal.get("outcome") != "timeout" for signal in signals)


@pytest.mark.asyncio
async def test_account_auto_approval_cannot_deduplicate_module_prompt(team):
    db, _ = team
    UserService(db).update_user_metadata("alice", {"tool_approval_mode": "full"})
    scoped = asyncio.create_task(_gate("/myspace/same.txt", approval_user_id=None))
    try:
        pending = await pending_on(confirms, "alice")
        assert all("_approval_user_id" not in item for item in pending)
        assert await _gate("/myspace/same.txt", timeout=2) is None
        assert not scoped.done()
    finally:
        await _cancel_all(scoped)


@pytest.mark.asyncio
async def test_account_session_grant_cannot_release_module_prompt(team):
    first = asyncio.create_task(_gate("/myspace/grant.txt"))
    module = None
    try:
        pending = await pending_on(confirms, "alice")
        assert (await confirms.set_decision_shared("alice", pending[0]["confirm_id"], "allow_session"))["ok"]
        assert await first is None
        assert await _gate("/myspace/grant-again.txt") is None
        module = asyncio.create_task(_gate("/myspace/module.txt", approval_user_id=None))
        await pending_on(confirms, "alice")
        assert not module.done()
    finally:
        await _cancel_all(first, module)


@pytest.mark.asyncio
async def test_cancelled_waiter_does_not_claim_execution():
    chat = "cancel-execution-" + uuid.uuid4().hex
    first = asyncio.create_task(_gate("/myspace/same.txt", chat_id=chat, op="edit", approval_user_id=None))
    second = asyncio.create_task(_gate("/myspace/same.txt", chat_id=chat, op="edit", approval_user_id=None))
    try:
        cid = (await pending_on(confirms, chat))[0]["confirm_id"]
        for _ in range(100):
            if confirms.state.process_state().CHATS[chat].pending[cid].waiters == 2:
                break
            await asyncio.sleep(0.01)
        assert (await confirms.set_decision_shared(chat, cid, "allow"))["ok"]
        first.cancel()
        results = await asyncio.gather(first, second, return_exceptions=True)
        assert isinstance(results[0], asyncio.CancelledError) and results[1] is None
    finally:
        await _cancel_all(first, second)


@pytest.mark.asyncio
async def test_relayed_close_reports_decision_not_timeout(team):
    waiting = asyncio.create_task(_gate("/myspace/approved.txt", op="write", timeout=5))
    try:
        pending = await pending_on(confirms, "alice")
        await confirms.set_decision_shared("alice", pending[0]["confirm_id"], "allow")
        assert await asyncio.wait_for(waiting, 2) is None
    finally:
        await _cancel_all(waiting)
    opened, closed = _drain_relayed("alice")
    assert opened["kind"] == "myspace" and not opened.get("expired")
    assert closed["expired"] and closed["outcome"] == "decided" and closed["confirm_id"] == opened["confirm_id"]
    assert not any(key.startswith("_") for key in opened)


@pytest.mark.asyncio
async def test_relayed_close_reports_real_timeout(team):
    result = await _gate("/myspace/late.txt", op="write", timeout=0.3)
    assert result["status"] == "confirm_timeout"
    closed = _drain_relayed("alice")[-1]
    assert closed["expired"] and closed["outcome"] == "timeout"
