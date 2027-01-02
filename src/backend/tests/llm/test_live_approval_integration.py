"""End-to-end permission-change handling through the shared interaction store."""

import asyncio
import uuid

import pytest
from core.agent.interaction import confirmation as confirms
from core.chat.messages.tool_log import build_interaction_event
from core.foundation.auth.accounts.users import UserService
from core.workspace.sandbox.permissions.approval import resolve_approval_mode
from sqlalchemy import event
from tests.http_support import make_api_client
from tests.llm.conftest import pending_on, running
from tests.storage.project_fixtures import team  # noqa: F401

pytestmark = pytest.mark.usefixtures("local_interactions")


def _gate(path: str, *, chat_id="alice", op="delete", timeout=3, approval_user_id="alice"):
    kwargs = {} if approval_user_id is None else {"approval_user_id": approval_user_id}
    return confirms.gate(
        chat_id=chat_id, op=op, logical_path=path, interactive=True, timeout=timeout, **kwargs
    )


def _full_access(db):
    UserService(db).update_user_metadata("alice", {"tool_approval_mode": "full"})


def _drain_relayed(chat_id: str = "alice"):
    queue, signals = confirms.get_ui_queue(chat_id), []
    while queue is not None and not queue.empty():
        signals.append(build_interaction_event("file_confirm", queue.get_nowait(), chat_id))
    return signals


async def test_full_setting_releases_waiting_permissions_but_not_questions(team):
    options = [{"id": "one", "title": "One"}]
    pick = confirms.pick(
        chat_id="alice", question="Choose a design", options=options, interactive=True, timeout=5
    )
    async with running(_gate("/myspace/a.txt", timeout=5), pick) as [permission, choice]:
        await pending_on(confirms, "alice", 2)
        _full_access(team[0])
        assert await asyncio.wait_for(permission, 2) is None
        assert not choice.done()


async def test_account_auto_approval_cannot_release_or_deduplicate_module_prompt(team):
    _full_access(team[0])
    async with running(_gate("/myspace/same.txt", approval_user_id=None)) as [scoped]:
        pending = await pending_on(confirms, "alice")
        assert all("_approval_user_id" not in item for item in pending)
        assert await _gate("/myspace/same.txt", timeout=2) is None
        assert not scoped.done()
        assert len(await confirms.get_all_pending_shared("alice")) == 1  # no dialog under "full"


async def test_account_session_grant_cannot_release_module_prompt(team):
    async with running(_gate("/myspace/grant.txt")) as [first]:
        cid = (await pending_on(confirms, "alice"))[0]["confirm_id"]
        assert (await confirms.set_decision_shared("alice", cid, "allow_session"))["ok"]
        assert await first is None
    assert await _gate("/myspace/grant-again.txt") is None
    async with running(_gate("/myspace/module.txt", approval_user_id=None)) as [module]:
        await pending_on(confirms, "alice")
        assert not module.done()


async def test_cancelled_waiter_does_not_claim_execution():
    chat = "cancel-execution-" + uuid.uuid4().hex
    gates = [_gate("/myspace/same.txt", chat_id=chat, approval_user_id=None) for _ in range(2)]
    async with running(*gates) as [first, second]:
        cid = (await pending_on(confirms, chat))[0]["confirm_id"]
        async with asyncio.timeout(2):
            while confirms.state.process_state().CHATS[chat].pending[cid].waiters < 2:
                await asyncio.sleep(0.01)
        assert (await confirms.set_decision_shared(chat, cid, "allow"))["ok"]
        first.cancel()
        results = await asyncio.gather(first, second, return_exceptions=True)
        assert isinstance(results[0], asyncio.CancelledError) and results[1] is None


async def test_relayed_close_tells_a_decision_from_a_timeout(team):
    async with running(_gate("/myspace/approved.txt", op="write", timeout=5)) as [waiting]:
        cid = (await pending_on(confirms, "alice"))[0]["confirm_id"]
        await confirms.set_decision_shared("alice", cid, "allow")
        assert await asyncio.wait_for(waiting, 2) is None
    opened, closed = _drain_relayed()
    assert opened["kind"] == "myspace" and not opened.get("expired")
    assert not any(key.startswith("_") for key in opened)
    assert closed["expired"] and closed["outcome"] == "decided"
    assert closed["confirm_id"] == opened["confirm_id"] == cid

    late = await _gate("/myspace/late.txt", op="write", timeout=0.3)
    assert late["status"] == "confirm_timeout"
    closed = _drain_relayed()[-1]
    assert closed["expired"] and closed["outcome"] == "timeout"


@pytest.mark.parametrize("decision", ["allow", "deny"])
async def test_only_the_chat_owner_decides_through_the_endpoint(team, decision):
    from api.routes.v1.chats.confirms import router

    def post(user, confirm_id):
        client = make_api_client(router, user=user)
        body = {"confirm_id": confirm_id, "decision": decision}
        response = client.post("/alice/file-confirm", json=body)
        return response.status_code, (response.json().get("data") or {}).get("stale", False)

    async with running(_gate("/myspace/a.txt", op="write", timeout=5)) as [waiting]:
        cid = (await pending_on(confirms, "alice"))[0]["confirm_id"]
        assert await asyncio.to_thread(post, "bob", cid) == (404, False)
        assert await asyncio.to_thread(post, "alice", "deadbeef") == (200, True)
        assert not waiting.done()
        assert await asyncio.to_thread(post, "alice", cid) == (200, False)
        result = await asyncio.wait_for(waiting, 2)
    assert result is None if decision == "allow" else result["status"] == "denied_by_user"


def test_the_saved_preset_is_one_query_and_unknown_users_are_asked(team):
    db, _ = team
    _full_access(db)
    statements = []

    def record(*args):
        statements.append(args[2])

    event.listen(db.get_bind(), "before_cursor_execute", record)
    try:
        assert resolve_approval_mode(None, user_id="alice") == "full"
        assert len(statements) == 1
        assert resolve_approval_mode(None, user_id="bob") == "ask"
        assert resolve_approval_mode(None, user_id="nobody") == "ask"
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", record)
