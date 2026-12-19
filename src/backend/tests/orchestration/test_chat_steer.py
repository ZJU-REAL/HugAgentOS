"""Mid-run chat steering: Redis hand-off and ReAct middleware behavior."""

from types import SimpleNamespace

import core.agent_runtime.runner as runner
import core.chat.runtime.handoff as handoff
import core.chat.runtime.worker as worker
import core.chat.service as services_ChatService_module
import core.runs.clock as clock
import core.runs.events.writer as writer
import core.runs.ownership as ownership
import core.runs.runtime as runtime
import fakeredis.aioredis
import pytest
from agentscope.message import ToolCallBlock, ToolResultState
from agentscope.tool._response import ToolChunk
from core.chat import steer as chat_steer_service
from core.chat.service import ChatService
from core.chat.steer_hook import SteeringHook
from core.infra import change_signal
from core.chat.steer_queue import SteerQueue
from core.db.models import ChatMessage, ChatRun, ChatSession, ChatSteerQueueItem
from core.runs.journal import RunJournal, RunLeaseLost
from tests.db_support import file_engine, session_factory, share_factory
from tests.orchestration.conftest import (
    accept_chat_run,
    async_noop,
    expire_run_lease,
    stub_post_run_side_effects,
)
from tests.orchestration.hook_support import make_adapter


@pytest.fixture()
def durable_steer_env(tmp_path, monkeypatch):
    engine = file_engine(tmp_path / "chat-steer.sqlite")
    sessions = session_factory(engine)
    with sessions() as db:
        db.add(ChatSession(chat_id="chat-1", user_id="user-1", title="test"))
        db.commit()
    accept_chat_run(sessions, "r1", message_id="m1")
    monkeypatch.setattr(chat_steer_service, "SessionLocal", sessions)
    yield sessions
    engine.dispose()


def _patch_fake_redis(monkeypatch):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr("core.infra.ephemeral.get_redis", lambda **_: redis)
    return redis


async def _run_durable_steer_workflow(
    sessions, monkeypatch, *, steer_id: str, message: str, workflow_factory, add_user_msg: bool = False
):
    queue = SteerQueue(sessions)
    accepted = queue.accept(
        target_run_id="r1", chat_id="chat-1", user_id="user-1",
        steer_id=steer_id, message=message, replace_latest=False,
    )
    claimed = queue.claim_next("r1", owner="delivery-owner", lease_seconds=90)
    assert claimed is not None

    share_factory(monkeypatch, sessions)
    monkeypatch.setattr(runner, "astream_chat_workflow", workflow_factory(claimed))
    monkeypatch.setattr(writer, "xadd_event", async_noop)
    monkeypatch.setattr(writer, "expire_stream", async_noop)
    stub_post_run_side_effects(monkeypatch)
    if add_user_msg:
        with sessions() as db:
            ChatService(db).add_message(chat_id="chat-1", role="user", content="原问题")

    await worker._run_workflow(
        run_id="r1", chat_id="chat-1", user_id="user-1", message_id="m1",
        session_messages=[{"role": "user", "content": "原问题"}],
        effective_user_message="原问题", raw_user_message="原问题",
        context={"chat_id": "chat-1", "user_id": "user-1"},
        model_name="test-model", journal_owner="run-owner",
    )
    return accepted


@pytest.mark.asyncio
async def test_pending_steer_round_trip_is_single_consumer(durable_steer_env, monkeypatch):
    _patch_fake_redis(monkeypatch)
    await chat_steer_service.put_pending_steer("r1", {"steer_id": "s1", "message": "换一种实现", "run_id": "r1"})

    claimed = await chat_steer_service.take_pending_steer("r1", owner="worker-1")
    assert (claimed["steer_id"], claimed["message"], claimed["status"], claimed["claim_owner"]) == (
        "s1", "换一种实现", "claimed", "worker-1"
    )
    assert await chat_steer_service.take_pending_steer("r1") is None


@pytest.mark.asyncio
async def test_withdraw_only_removes_matching_steer(durable_steer_env, monkeypatch):
    _patch_fake_redis(monkeypatch)
    await chat_steer_service.put_pending_steer("r1", {"steer_id": "newer", "message": "保留这条"})

    assert await chat_steer_service.remove_pending_steer("r1", "older") is False
    assert (await chat_steer_service.take_pending_steer("r1"))["steer_id"] == "newer"


@pytest.mark.asyncio
async def test_redis_loss_does_not_drop_database_instruction(durable_steer_env, monkeypatch):
    redis = _patch_fake_redis(monkeypatch)
    await chat_steer_service.put_pending_steer("r1", {"steer_id": "db-first", "message": "数据库里的指令"})
    await redis.flushall()

    claimed = await chat_steer_service.take_pending_steer("r1", owner="worker-db")
    assert (claimed["steer_id"], claimed["message"]) == ("db-first", "数据库里的指令")
    with durable_steer_env() as db:
        assert db.get(ChatSteerQueueItem, claimed["queue_id"]).status == "claimed"


@pytest.mark.asyncio
async def test_redis_notification_failure_happens_after_durable_accept(durable_steer_env, monkeypatch):
    class BrokenRedis:
        async def set(self, *_args, **_kwargs):
            raise ConnectionError("redis unavailable")

    monkeypatch.setattr("core.infra.ephemeral.get_redis", lambda **_: BrokenRedis())
    accepted = await chat_steer_service.put_pending_steer("r1", {"steer_id": "db-before-redis", "message": "先写数据库"})

    with durable_steer_env() as db:
        row = db.get(ChatSteerQueueItem, accepted["queue_id"])
        assert (row.status, row.message) == ("accepted", "先写数据库")


@pytest.mark.asyncio
async def test_default_hook_reads_the_queue_once_until_a_steer_is_accepted(durable_steer_env, monkeypatch):
    """Cost property against the real queue: boundaries of a run without steers
    send no SQL after the first look; an accepted steer is claimed at the next one."""
    from sqlalchemy import event

    from core.harness.hooks import DecisionKind

    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr("core.infra.ephemeral.get_redis", lambda **_: redis)
    monkeypatch.setattr(change_signal, "redis_configured", lambda: False)
    engine = durable_steer_env.kw["bind"]
    statements = []

    def count(_conn, _cursor, statement, *_args):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        hook = SteeringHook()
        tool = SimpleNamespace(run_id="r1")
        for _ in range(10):
            assert await hook.poll("r1") is None
            assert (await hook.before_tool(tool)).kind == DecisionKind.CONTINUE
        assert len(statements) == 1

        await chat_steer_service.put_pending_steer("r1", {"steer_id": "s1", "message": "改用方案二"})
        statements.clear()
        decision = await hook.before_tool(tool)
        assert decision.kind == DecisionKind.REJECT
        assert hook.delivery["steer_id"] == "s1" and hook.delivery["status"] == "claimed"
        assert statements  # the look and the claim
    finally:
        event.remove(engine, "before_cursor_execute", count)


class _Queue:
    """The steer queue as the hook's gate reads it: seconds until a steer is claimable."""

    def __init__(self, delay):
        self.delay = delay

    async def __call__(self, _run_id):
        return self.delay



@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("deliveries", "expected_executed", "expected_state", "run_reasoning", "model_event", "expected_substrings"),
    [
        pytest.param(
            [{"steer_id": "s1", "message": "先停下来，改查第二个方案"}],
            False, ToolResultState.INTERRUPTED, True, "model-started", ("改查第二个方案",),
            id="interrupts_tool_then_injects",
        ),
        pytest.param(
            [None, {"steer_id": "s2", "message": "工具完成后，改做新的问题"}],
            True, ToolResultState.SUCCESS, True, "next-model-started",
            ("工具完成后，改做新的问题", "上一轮工具结果已经完成"),
            id="injects_steer_received_while_tool_running",
        ),
        pytest.param(
            [None],
            True, ToolResultState.SUCCESS, False, None, (),
            id="pass_through_without_pending_steer",
        ),
    ],
)
async def test_steering_middleware_behavior(
    monkeypatch, deliveries, expected_executed, expected_state, run_reasoning, model_event, expected_substrings
):
    polls = 0

    async def take_pending_steer(run_id: str):
        nonlocal polls
        assert run_id == "r1"
        polls += 1
        return deliveries[min(polls - 1, len(deliveries) - 1)]

    monkeypatch.setattr(chat_steer_service, "take_pending_steer", take_pending_steer)
    middleware = make_adapter(*SteeringHook(claimable_in=_Queue(0)).specs())
    agent = SimpleNamespace(state=SimpleNamespace(run_id="r1", context=[], steer_delivery=None))
    tool_executed = False

    async def tool_handler(**_kwargs):
        nonlocal tool_executed
        tool_executed = True
        yield ToolChunk(content=[], state=ToolResultState.SUCCESS)

    results = [
        item async for item in middleware.on_acting(
            agent, {"tool_call": ToolCallBlock(id="steer-tool", name="test_tool", input="{}")}, tool_handler
        )
    ]
    assert tool_executed is expected_executed
    assert results[-1].state == expected_state

    if run_reasoning:
        async def model_handler(**_kwargs):
            yield model_event

        model_events = [item async for item in middleware.on_reasoning(agent, {}, model_handler)]
        assert polls == len(deliveries)
        assert model_events == [model_event]
        assert agent.state.steer_delivery == deliveries[-1]
        assert agent.state.context[-1].role == "user"
        text = agent.state.context[-1].content[0].text
        for sub in expected_substrings:
            assert sub in text


@pytest.mark.asyncio
async def test_executor_persists_steer_at_the_stream_boundary(monkeypatch):
    persisted, emitted = [], []

    class FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def get(self, *_args):
            return SimpleNamespace(operation_seq=1, snapshot_version=1, recovery_snapshot=None)

        def add(self, row):
            persisted.append((row.role, row.content, row.message_id))

    class FakeChatService:
        def __init__(self, _db):
            pass

        def add_message(self, **kwargs):
            persisted.append((kwargs["role"], kwargs["content"], kwargs["message_id"]))

        def upsert_message(self, **kwargs):
            persisted.append((kwargs["role"], kwargs["content"], kwargs["message_id"]))

    class FakeJournal:
        def __init__(self):
            self.offset = 0

        def claim(self, *_args, **_kwargs):
            return True

        def renew(self, *_args, **_kwargs):
            return True

        def append_operation(self, *_args, **kwargs):
            if kwargs.get("commit_effect") is not None:
                kwargs["commit_effect"](FakeSession())

        def save_snapshot(self, *_args, **_kwargs):
            return None

        def complete(self, *_args, **kwargs):
            if kwargs.get("commit_effect") is not None:
                kwargs["commit_effect"](FakeSession())
            return True

        def allocate_event_offset(self, *_args, count=1, **_kwargs):
            first = self.offset + 1
            self.offset += count
            return first

        def require_lease(self, *_args, **_kwargs):
            return None

    async def fake_workflow(**_kwargs):
        yield {"type": "content", "delta": "前半段"}
        yield {"type": "steer_applied", "steer_id": "s1", "message": "改用第二种方案"}
        yield {"type": "content", "delta": "后半段"}
        yield {"type": "meta", "is_markdown": False, "usage": {}}

    async def fake_xadd(_run_id, _offset, event):
        emitted.append(dict(event))

    share_factory(monkeypatch, lambda: FakeSession())
    monkeypatch.setattr(runtime, "get_run", lambda _run_id: SimpleNamespace(request_payload={}, status="running"))
    monkeypatch.setattr(services_ChatService_module, "ChatService", FakeChatService)
    monkeypatch.setattr(handoff, "_persisted_history", lambda *_args: [])
    fake_journal = FakeJournal()
    monkeypatch.setattr(ownership, "journal", lambda: fake_journal)
    monkeypatch.setattr(runner, "astream_chat_workflow", fake_workflow)
    monkeypatch.setattr(writer, "xadd_event", fake_xadd)
    monkeypatch.setattr(ownership, "_claim_run_execution", lambda _run_id: clock._utcnow())
    monkeypatch.setattr(ownership, "_acknowledge_terminal_writer", lambda _run_id: False)
    monkeypatch.setattr(ownership, "_finalize_run", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(handoff, "_commit_queued_handoff_in_session", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(runtime, "is_run_cancelled", lambda _run_id: False)
    monkeypatch.setattr(writer, "expire_stream", async_noop)
    stub_post_run_side_effects(monkeypatch)

    context = {"chat_id": "c1", "user_id": "u1"}
    await worker._run_workflow(
        run_id="r1", chat_id="c1", user_id="u1", message_id="m1", assistant_chat_seq=1,
        session_messages=[], effective_user_message="原始问题", raw_user_message="原始问题",
        context=context, model_name="test-model",
    )

    assert [(role, content) for role, content, _ in persisted] == [
        ("assistant", "前半段"), ("user", "改用第二种方案"), ("assistant", ""), ("assistant", "后半段"),
    ]
    steer_event = next(event for event in emitted if event.get("type") == "steer_applied")
    assert steer_event["previous_assistant_message_id"] == "m1"
    assert persisted[-2][2] == steer_event["next_assistant_message_id"]
    assert persisted[-1][2] == steer_event["next_assistant_message_id"]
    assert context["message_id"] == steer_event["next_assistant_message_id"]


@pytest.mark.asyncio
async def test_executor_atomically_applies_claimed_queue_item(durable_steer_env, monkeypatch):
    sessions = durable_steer_env

    def make_workflow(claimed):
        async def fake_workflow(**_kwargs):
            yield {"type": "content", "delta": "旧方案"}
            yield {"type": "steer_applied", **claimed.as_payload()}
            yield {"type": "content", "delta": "新方案"}
            yield {"type": "meta", "is_markdown": False, "usage": {}}
        return fake_workflow

    accepted = await _run_durable_steer_workflow(
        sessions, monkeypatch, steer_id="durable-steer", message="改用数据库方案", workflow_factory=make_workflow
    )

    with sessions() as db:
        applied = db.get(ChatSteerQueueItem, accepted.queue_id)
        run = db.get(ChatRun, "r1")
        messages = (
            db.query(ChatMessage)
            .filter(ChatMessage.chat_id == "chat-1")
            .order_by(ChatMessage.created_at, ChatMessage.message_id)
            .all()
        )
        assert (applied.status, applied.applied_run_id) == ("applied", "r1")
        assert applied.applied_operation_seq is not None
        assert run.status == "completed"
        assert [(row.role, row.content) for row in messages] == [
            ("assistant", "旧方案"), ("user", "改用数据库方案"), ("assistant", "新方案"),
        ]


@pytest.mark.asyncio
async def test_crash_after_steer_ack_safe_stops_with_exact_post_steer_context(durable_steer_env, monkeypatch):
    sessions = durable_steer_env

    def make_workflow(claimed):
        async def crashing_workflow(**_kwargs):
            yield {"type": "content", "delta": "崩溃前回答"}
            yield {"type": "steer_applied", **claimed.as_payload()}
            raise RunLeaseLost("simulated process loss after durable steer commit")
        return crashing_workflow

    accepted = await _run_durable_steer_workflow(
        sessions, monkeypatch, steer_id="crash-steer", message="崩溃后也要继续",
        workflow_factory=make_workflow, add_user_msg=True,
    )
    expire_run_lease(sessions, "r1")
    decisions = RunJournal(sessions).recover()

    assert len(decisions) == 1
    assert decisions[0].action == "needs_attention"
    worker_args = decisions[0].snapshot["worker_args"]
    assert worker_args["effective_user_message"] == "崩溃后也要继续"
    assert worker_args["context"]["message_id"] != "m1"
    assert worker_args["session_messages"] == [
        {"role": "user", "content": "原问题"},
        {"role": "assistant", "content": [{"type": "text", "text": "崩溃前回答"}]},
        {"role": "user", "content": "崩溃后也要继续"},
    ]
    with sessions() as db:
        assert db.get(ChatSteerQueueItem, accepted.queue_id).status == "applied"
