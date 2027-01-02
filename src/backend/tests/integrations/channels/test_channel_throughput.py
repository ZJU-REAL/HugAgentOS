"""What one message or one bot may hold up: platform calls that do not depend on each other run side by side."""

import asyncio
import sys
from types import SimpleNamespace

import httpx
import pytest
from integrations.channels import inbound
from integrations.channels.adapters import _common
from integrations.channels.protocol import SendResult
from tests.integrations.channels.bot_support import DingTalkAdapter, _dws_conn, _inbound


class SlowAdapter:
    """The placeholder takes a while; ``log`` is the order in which things reached the platform."""

    caps = SimpleNamespace(supports_markdown=False, max_message_len=0)

    def __init__(self):
        self.log, self.released = [], asyncio.Event()

    async def send_placeholder(self, conn, msg, text):
        self.log.append("placeholder")
        await self.released.wait()
        return SendResult.ok("ph")

    async def edit_message(self, conn, mid, text):
        self.log.append(("edit", mid, text))
        return SendResult.ok(mid)

    async def send_text(self, conn, msg, text):
        self.log.append(("text", text))
        return SendResult.ok()


@pytest.fixture
def steps(monkeypatch):
    """process_inbound with its database steps replaced by a table of answers."""
    adapter = SlowAdapter()
    answers = {
        "_inbound_target": SimpleNamespace(
            owner_user_id="u", channel_id="c", channel_type="lark", config={}
        ),
        "module_route": None,
        "_session_for": "chat",
    }

    async def in_session(fn, *args):
        if fn.__name__ == "_admit_run":
            adapter.log.append("admitted")
        answer = answers.get(fn.__name__, ("run", {}, []) if fn.__name__ == "_admit_run" else None)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def start_run(run, turn_input):
        adapter.log.append("started")
        return SimpleNamespace(run_id="run")

    async def collect(run_id):
        return "答案", []

    monkeypatch.setattr(inbound, "run_in_session", in_session)
    monkeypatch.setattr(inbound, "get_adapter", lambda kind: adapter)
    monkeypatch.setattr(inbound.launch, "start_run", start_run)
    monkeypatch.setattr(inbound.inbound_delivery, "collect_reply", collect)
    return SimpleNamespace(adapter=adapter, answers=answers)


async def test_the_run_starts_before_the_placeholder_is_confirmed_and_the_reply_after(steps):
    task = asyncio.create_task(inbound.process_inbound(_inbound("p", "p2p", text="你好")))
    for _ in range(50):
        await asyncio.sleep(0)
    # Sent, not yet confirmed: the run is already on, and its reply still waits.
    assert {"placeholder", "admitted", "started"} == set(steps.adapter.log)
    steps.adapter.released.set()
    await task
    assert steps.adapter.log[-1] == ("edit", "ph", "答案")


async def test_a_message_that_cannot_be_prepared_does_not_leave_the_placeholder_behind(steps):
    steps.adapter.released.set()
    steps.answers["_admit_run"] = RuntimeError("busy")
    await inbound.process_inbound(_inbound("p", "p2p", text="你好"))
    kind, mid, text = steps.adapter.log[-1]
    assert (kind, mid) == ("edit", "ph") and "出错" in text


async def test_a_file_that_cannot_be_downloaded_is_answered(steps):
    steps.adapter.released.set()
    msg = _inbound("p", "p2p", text="")
    msg.attachments = [{"key": "k", "name": "大文件.zip"}]
    await inbound.process_inbound(msg)
    assert (
        steps.adapter.log[-1][:2] == ("edit", "ph") and "文件没有收到" in steps.adapter.log[-1][2]
    )


async def test_a_cancelled_message_cancels_its_placeholder(steps):
    task = asyncio.create_task(inbound.process_inbound(_inbound("p", "p2p", text="你好")))
    for _ in range(50):
        await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len([t for t in asyncio.all_tasks() if t is not asyncio.current_task()]) == 0


async def test_a_token_is_cached_per_secret():
    cache, fetched = {}, []

    async def get(secret):
        async def fetch():
            fetched.append(secret)
            return "token-" + secret, 7200

        return await _common.cached_token(cache, "app", secret, fetch)

    assert [await get("a"), await get("a"), await get("b"), await get("a")] == [
        "token-a",
        "token-a",
        "token-b",
        "token-a",
    ]
    assert fetched == ["a", "b"]


async def test_group_history_starts_no_cli_for_an_owner_without_dingtalk(monkeypatch):
    calls = []

    async def run(owner, args, timeout=40):
        calls.append(owner)
        return "", "", 2

    monkeypatch.setattr("integrations.dingtalk.service._run_dws", run)
    for connected, expected in ((False, 0), (True, 1)):
        monkeypatch.setattr("integrations.dingtalk.service.may_run_dws", lambda owner: connected)
        assert await DingTalkAdapter().fetch_history(_dws_conn(), "cid", since_ms=0, limit=5) == []
        assert len(calls) == expected


async def test_a_cancelled_cli_call_kills_the_cli(tmp_path):
    from integrations.cli_process import run_cli

    mark = tmp_path / "alive"
    code = f"import time; time.sleep(1.0); open({str(mark)!r}, 'w').close()"
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(run_cli(sys.executable, ["-c", code], env={}, timeout=30), 0.3)
    await asyncio.sleep(1.3)
    assert not mark.exists()


def test_clients_share_one_tls_context():
    from core.foundation.infra.network.outbound_http import tls_context

    assert (
        tls_context() is tls_context()
        and tls_context().verify_mode == httpx.create_ssl_context().verify_mode
    )


async def test_a_desktop_run_survives_a_lost_renewal(monkeypatch):
    from core.foundation.infra.exceptions import AccessDeniedError, BadRequestError
    from integrations.channels import desktop_worker as worker

    finished, failures = [], [BadRequestError("offline"), None]

    async def handle(msg):
        await asyncio.sleep(0.2)
        finished.append(msg.text)

    async def post(captured, path, payload):
        failure = failures.pop(0) if failures else None
        if failure:
            raise failure

    async def step(fn, *args):
        return "local"

    real_wait = asyncio.wait
    monkeypatch.setattr(
        worker.asyncio, "wait", lambda tasks, timeout: real_wait(tasks, timeout=0.05)
    )
    monkeypatch.setattr("integrations.channels.inbound.handle_inbound", handle)
    monkeypatch.setattr(worker, "cloud_post", post)
    monkeypatch.setattr(worker, "run_db", step)
    monkeypatch.setattr(worker.bridge_identity, "require_current_account", lambda captured: None)
    item = {
        "delivery_id": "d",
        "lease": "l",
        "binding_id": "b",
        "caps": {"channel_type": "lark"},
        "message": {
            "channel_id": "c",
            "channel_type": "lark",
            "text": "你好",
            "external_conversation_id": "p",
            "chat_type": "p2p",
        },
    }
    assert await worker.run_delivery(None, None, None, None, item) is None and finished == ["你好"]
    # A lease the cloud says is gone still ends the run.
    failures[:] = [AccessDeniedError("gone")]
    with pytest.raises(AccessDeniedError):
        await worker.run_delivery(None, None, None, None, item)
    assert finished == ["你好"]
