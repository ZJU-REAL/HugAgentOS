"""Human interaction contracts across independently imported worker registries."""

import asyncio
import importlib.util
import sys
import time
import uuid

import pytest
from core.agent.interaction import confirmation as confirms
from core.agent.interaction import user_questions
from tests.llm.conftest import pending_on, running

_GO = [{"id": "q", "question": "Go?"}]


@pytest.fixture(autouse=True, params=["local", "redis", "delayed"])
def shared_store(request, monkeypatch):
    from core.foundation.infra import ephemeral

    class DelayedState(ephemeral.LocalEphemeralState):
        async def put(self, key, value, *, ttl):
            await asyncio.sleep(0.02)
            await super().put(key, value, ttl=ttl)

    if request.param == "redis":
        import fakeredis.aioredis

        client = fakeredis.aioredis.FakeRedis(decode_responses=True, protocol=2)
        monkeypatch.setattr(ephemeral, "get_redis", lambda: client)
        monkeypatch.setattr(ephemeral, "redis_configured", lambda: True)
        store = ephemeral.RedisEphemeralState()
    else:
        store = DelayedState() if request.param == "delayed" else ephemeral.LocalEphemeralState()
    for module in (
        "core.foundation.infra.ephemeral",
        "core.agent.interaction.store",
        "integrations.yida.service",
    ):
        monkeypatch.setattr(module + ".get_ephemeral_state", lambda: store)
    return store


@pytest.fixture
def chat():
    return "chat-" + uuid.uuid4().hex


def worker_copy(module):
    name = module.__name__ + "_worker_" + uuid.uuid4().hex
    spec = importlib.util.spec_from_file_location(name, module.__file__)
    worker = importlib.util.module_from_spec(spec)
    sys.modules[name] = worker
    spec.loader.exec_module(worker)
    return worker


def _gate(chat, path="/myspace/example.txt", *, worker=confirms, timeout=3, **kwargs):
    return worker.gate(
        chat_id=chat, op="write", logical_path=path, interactive=True, timeout=timeout, **kwargs
    )


async def test_answer_on_other_worker_resumes_original_tool(chat):
    receiver = worker_copy(user_questions)
    question = {"id": "scope", "question": "?", "options": [{"label": "One"}, {"label": "Two"}]}
    async with running(user_questions.ask(chat_id=chat, questions=[question], timeout=3)) as [ask]:
        request = (await pending_on(receiver, chat))[0]
        assert await receiver.answer_shared(
            chat, request["request_id"], [{"id": "scope", "selected": ["option_1"]}]
        ) == {"ok": True, "outcome": "answered"}
        result = await asyncio.wait_for(ask, 1)
        assert result["answers"][0]["selected_labels"] == ["One"]
        assert await receiver.get_all_pending_shared(chat) == []


@pytest.mark.parametrize("kind", ["myspace", "automation", "local_cmd", "tool:demo"])
async def test_confirmation_on_other_worker_resumes_once(kind, chat):
    receiver = worker_copy(confirms)
    async with running(_gate(chat, kind=kind)) as [waiting]:
        cid = (await pending_on(receiver, chat))[0]["confirm_id"]
        assert (await receiver.set_decision_shared(chat, cid, "allow"))["ok"]
        assert not (await receiver.set_decision_shared(chat, cid, "deny"))["ok"]
        assert await asyncio.wait_for(waiting, 1) is None


async def test_parallel_duplicate_writes_execute_only_once(chat):
    receiver = worker_copy(confirms)
    async with running(*(_gate(chat) for _ in range(3))) as tasks:
        pending = await pending_on(receiver, chat)
        assert len(pending) == 1
        assert (await receiver.set_decision_shared(chat, pending[0]["confirm_id"], "allow"))["ok"]
        results = await asyncio.wait_for(asyncio.gather(*tasks), 1)
        assert results.count(None) == 1
        assert sum(isinstance(r, dict) and r["status"] == "deduplicated" for r in results) == 2


async def test_design_choice_accepts_only_its_own_options(chat):
    receiver = worker_copy(confirms)
    options = [{"id": "blue", "title": "Blue"}]
    pick = confirms.pick(
        chat_id=chat, question="Style?", options=options, interactive=True, timeout=2
    )
    async with running(pick) as [waiting]:
        cid = (await pending_on(receiver, chat))[0]["confirm_id"]
        for target, decision in (
            (chat + "other", ("choice", "blue")),
            (chat, ("allow",)),
            (chat, ("choice", "unknown")),
        ):
            assert not (await receiver.set_decision_shared(target, cid, *decision))["ok"]
        assert (await receiver.set_decision_shared(chat, cid, "choice", "blue"))["ok"]
        assert await waiting == {"status": "chosen", "option_id": "blue"}


async def test_session_allow_does_not_override_deny_or_cross_permission_scope(chat):
    receiver = worker_copy(confirms)
    kind = "local_path:write"
    paths = ["/project/a.txt", "/project/b.txt", "/elsewhere/c.txt"]
    async with running(*(_gate(chat, path, kind=kind) for path in paths)) as tasks:
        ids = {p["logical_path"]: p["confirm_id"] for p in await pending_on(receiver, chat, 3)}
        assert (await receiver.set_decision_shared(chat, ids[paths[1]], "deny"))["ok"]
        granted = await receiver.set_decision_shared(chat, ids[paths[0]], "allow_session")
        assert granted["ok"] and ids[paths[1]] not in granted["cascaded"]
        assert await tasks[0] is None
        assert (await tasks[1])["status"] == "denied_by_user"
        assert not tasks[2].done()
        later = {"worker": receiver, "timeout": 0.03}
        assert await _gate(chat, "/project/new.txt", kind=kind, **later) is None
        crossed = await _gate(chat, "/project/new.txt", kind="local_path:read", **later)
        assert crossed["status"] == "confirm_timeout"


@pytest.mark.parametrize(
    "allowed,denied",
    [("myspace", "tool_permission"), ("local_cmd", "myspace")],
)
async def test_permission_domains_are_neither_merged_nor_released_together(chat, allowed, denied):
    receiver = worker_copy(confirms)
    gates = [_gate(chat, "/same", kind=kind) for kind in (allowed, denied)]
    async with running(*gates) as [first, second]:
        ids = {p["kind"]: p["confirm_id"] for p in await pending_on(receiver, chat, 2)}
        granted = await receiver.set_decision_shared(chat, ids[allowed], "allow_session")
        assert granted["cascaded"] == [] and await first is None and not second.done()
        await receiver.set_decision_shared(chat, ids[denied], "deny")
        assert (await second)["status"] == "denied_by_user"


async def test_session_grant_cascades_and_resolves_concurrent_registration(chat):
    receiver = worker_copy(confirms)
    async with running(_gate(chat, "/first", kind="tool:scoped")) as [first]:
        cid = (await pending_on(receiver, chat))[0]["confirm_id"]
        async with running(_gate(chat, "/second", kind="tool:scoped")) as [second]:
            await asyncio.sleep(0)
            assert (await receiver.set_decision_shared(chat, cid, "allow_session"))["ok"]
            assert await asyncio.wait_for(asyncio.gather(first, second), 1) == [None, None]
            assert await receiver.get_all_pending_shared(chat) == []


@pytest.fixture
def yida_workers(monkeypatch):
    """Two workers' Yida services over one scripted OpenYida CLI, and the actions it ran."""
    from integrations.yida import service as original

    actions, replies = [], {}

    async def run_oauth(user_id, action, *arguments, timeout):
        actions.append(action)
        return await replies[action]()

    second = worker_copy(original)
    for module in (original, second):
        monkeypatch.setattr(module, "run_oauth", run_oauth)

    async def start():
        return {"status": "device_code_issued", "verification_url": "https://login.example/verify",
                "expires_at": (time.time() + 60) * 1000}

    replies["start"] = start
    return original.YidaService(), second.YidaService(), actions, replies


async def test_yida_login_continues_on_other_worker(yida_workers):
    owner, receiver, actions, replies = yida_workers
    outcomes = iter([{"status": "device_timeout"}, {"status": "connected", "corp_id": "org"}])

    async def poll():
        return next(outcomes)

    async def status():
        return {"status": "connected", "corp_id": "org"}

    replies.update(poll=poll, status=status)
    pending = await owner.start_login("user")
    assert pending["status"] == "pending"
    # The other worker shows the same link without asking the CLI.
    assert await receiver.get_status("user") == pending
    assert actions == ["start"]
    assert await receiver.poll_login("user") == pending
    assert (await receiver.poll_login("user"))["status"] == "connected"
    # The first worker must not go on showing the finished login as pending.
    assert (await owner.get_status("user"))["status"] == "connected"
    assert actions == ["start", "poll", "poll", "status"]


async def test_yida_workers_never_run_the_login_cli_at_once(yida_workers):
    owner, receiver, actions, replies = yida_workers
    polling, finish = asyncio.Event(), asyncio.Event()

    async def poll():
        polling.set()
        await finish.wait()
        return {"status": "connected", "corp_id": "org"}

    replies["poll"] = poll
    pending = await owner.start_login("user")
    async with running(receiver.poll_login("user")) as [waiting]:
        await asyncio.wait_for(polling.wait(), 1)
        for call in (owner.poll_login, owner.start_login, owner.probe_status):
            assert await asyncio.wait_for(call("user"), 1) == pending
        assert actions == ["start", "poll"]
        finish.set()
        assert (await asyncio.wait_for(waiting, 1))["status"] == "connected"
    # The lock is free again, so a new login can start on either worker.
    assert (await owner.start_login("user"))["status"] == "pending"


async def test_open_requests_of_every_chat_are_read_in_one_pass(chat, shared_store, monkeypatch):
    receiver, other = worker_copy(user_questions), "other:" + chat
    passes, keys = [], shared_store.keys

    async def counted(prefix):
        passes.append(prefix)
        return await keys(prefix)

    asks = [user_questions.ask(chat_id=c, questions=_GO, timeout=2) for c in (chat, other, chat)]
    async with running(*asks):
        await pending_on(receiver, chat, 2)
        await pending_on(receiver, other)
        monkeypatch.setattr(shared_store, "keys", counted)
        by_chat = await receiver.pending_by_chat_shared()
    assert {c: len(requests) for c, requests in by_chat.items()} == {chat: 2, other: 1}
    assert len(passes) == 1


async def test_answer_and_cancel_race_has_one_winner(chat):
    receiver = worker_copy(user_questions)
    async with running(user_questions.ask(chat_id=chat, questions=_GO, timeout=2)) as [ask]:
        request = (await pending_on(receiver, chat))[0]["request_id"]
        results = await asyncio.gather(
            receiver.answer_shared(chat, request, [{"id": "q", "custom": "Yes"}]),
            receiver.cancel_shared(chat, request),
        )
        [winner] = [result["outcome"] for result in results if result["ok"]]
        assert (await ask)["status"] == winner


async def test_cancel_on_other_worker_and_timeout_end_the_wait(chat):
    receiver = worker_copy(user_questions)
    async with running(user_questions.ask(chat_id=chat, questions=_GO, timeout=2)) as [ask]:
        request = (await pending_on(receiver, chat))[0]["request_id"]
        assert (await receiver.cancel_shared(chat, request))["ok"]
        assert (await ask)["status"] == "cancelled"
    assert await receiver.get_all_pending_shared(chat) == []
    late = await user_questions.ask(chat_id=chat, questions=_GO, timeout=0.03)
    assert late["status"] == "timeout"
