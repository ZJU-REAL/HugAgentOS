"""Batched steer delivery and module-profile runs on the core chat runtime."""

from datetime import datetime, timezone
from types import SimpleNamespace

import core.agent.turn.main_turn as runner
import core.chat.compaction.post_turn as compaction
import core.chat.suggestions.after_turn as followups
import core.runs.events.writer as writer
import pytest
from agentscope.message import ToolCallBlock, ToolResultState
from agentscope.tool._response import ToolChunk
from core.chat.steering import service as chat_steer_service
from core.chat.steering.hook import SteeringHook
from core.chat.steering.queue import SteerQueue
from core.foundation.db import models
from core.foundation.db.models import ChatMessage, ChatRun, ChatSession, ChatSteerQueueItem
from core.runs import control
from core.runs.journal.run_journal import RunJournal
from tests.db_support import file_engine, session_factory, share_factory
from tests.orchestration.conftest import UtcClock, start_test_run
from tests.orchestration.hook_support import make_adapter


def _clock() -> UtcClock:
    return UtcClock(datetime(2026, 11, 2, 8, 0, tzinfo=timezone.utc))


@pytest.fixture()
def sessions(tmp_path, monkeypatch):
    engine = file_engine(tmp_path / "steer-batch.sqlite", timeout=10)
    factory = session_factory(engine)
    with factory() as db:
        db.add(models.UserShadow(user_id="user-1", username="test"))
        db.flush()
        db.add(ChatSession(chat_id="chat-1", user_id="user-1", title="test"))
        db.commit()
    monkeypatch.setattr(chat_steer_service, "SessionLocal", factory)
    yield factory
    engine.dispose()


def _accept_run(sessions, clock=None):
    RunJournal(sessions, **({"clock": clock} if clock else {})).accept(
        run_id="r1",
        message_id="m1",
        chat_id="chat-1",
        user_id="user-1",
        request_payload={"kind": "chat"},
        recovery_snapshot={"kind": "chat", "worker_args": {}},
    )


def _queue(sessions, clock, messages):
    _accept_run(sessions, clock)
    queue = SteerQueue(sessions, clock=clock)
    for index, message in enumerate(messages):
        queue.accept(
            target_run_id="r1",
            chat_id="chat-1",
            user_id="user-1",
            steer_id=f"s{index}",
            message=message,
            replace_latest=False,
        )
    return queue


# ── SteerQueue.claim_batch ──────────────────────────────────────────────


def test_claim_batch_leases_every_pending_steer_in_order(sessions):
    queue = _queue(sessions, _clock(), ["one", "two", "three"])
    claimed = queue.claim_batch("r1", owner="w")

    assert [r.steer_id for r in claimed] == ["s0", "s1", "s2"]
    assert {r.status for r in claimed} == {"claimed"}
    assert {r.claim_owner for r in claimed} == {"w"}
    assert queue.claim_batch("r1", owner="other") == []
    assert queue.claim_next("r1", owner="other") is None


def test_claim_batch_always_takes_an_oversized_first_item(sessions):
    queue = _queue(sessions, _clock(), ["x" * 50, "y"])
    assert [r.steer_id for r in queue.claim_batch("r1", owner="w", max_chars=10)] == ["s0"]


def test_claim_batch_reclaims_expired_leases(sessions):
    clock = _clock()
    queue = _queue(sessions, clock, ["one", "two"])
    assert len(queue.claim_batch("r1", owner="dead", lease_seconds=30)) == 2

    clock.advance(31)
    reclaimed = queue.claim_batch("r1", owner="alive")
    assert [r.steer_id for r in reclaimed] == ["s0", "s1"]
    assert [r.delivery_attempt for r in reclaimed] == [2, 2]


# ── steer service ──────────────────────────────────────────────────────


async def _no_link(*_args, **_kwargs):
    return None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extra_fields", "expected_messages", "check_single_owner_and_drain"),
    [
        pytest.param(
            {"replace_latest": False},
            ["m0", "m1", "m2"],
            True,
            id="keeps_earlier_without_replace_latest",
        ),
        pytest.param({}, ["m2"], False, id="default_still_supersedes"),
    ],
)
async def test_put_pending_steer_replace_latest_modes(
    sessions, monkeypatch, extra_fields, expected_messages, check_single_owner_and_drain
):
    _accept_run(sessions)
    monkeypatch.setattr(chat_steer_service, "link_request", _no_link)

    for index in range(3):
        await chat_steer_service.put_pending_steer(
            "r1",
            {
                "chat_id": "chat-1",
                "user_id": "user-1",
                "steer_id": f"s{index}",
                "message": f"m{index}",
                **extra_fields,
            },
        )

    taken = await chat_steer_service.take_pending_steers("r1")
    assert [item["message"] for item in taken] == expected_messages
    if check_single_owner_and_drain:
        assert len({item["claim_owner"] for item in taken}) == 1
        assert await chat_steer_service.take_pending_steers("r1") == []


# ── SteeringHook ───────────────────────────────────────────────────────


def _agent():
    return SimpleNamespace(state=SimpleNamespace(run_id="r1", context=[], steer_delivery=None))


async def _run_tool(middleware, agent):
    executed = []

    async def tool_handler(**_kwargs):
        executed.append(True)
        yield ToolChunk(content=[], state=ToolResultState.SUCCESS)

    results = [
        item
        async for item in middleware.on_acting(
            agent, {"tool_call": ToolCallBlock(id="t", name="Bash", input="{}")}, tool_handler
        )
    ]
    return bool(executed), results[-1].state


async def _reason(middleware, agent):
    async def model_handler(**_kwargs):
        yield "model-started"

    return [item async for item in middleware.on_reasoning(agent, {}, model_handler)]


@pytest.mark.asyncio
async def test_interrupt_tools_false_lets_issued_tool_run_then_injects():
    delivery = {"steer_id": "s1", "message": "顺便看下日志"}

    async def take(_run_id):
        return delivery

    middleware = make_adapter(*SteeringHook(take, interrupt_tools=False).specs())
    agent = _agent()

    assert await _run_tool(middleware, agent) == (True, ToolResultState.SUCCESS)
    assert await _reason(middleware, agent) == ["model-started"]
    assert agent.state.steer_delivery == delivery
    text = agent.state.context[-1].content[0].text
    assert "顺便看下日志" in text and "上一轮工具结果已经完成" in text


@pytest.mark.asyncio
async def test_take_batch_injects_all_pending_as_one_item_and_acknowledges_once():
    items = [
        {"steer_id": f"s{i}", "queue_id": f"q{i}", "claim_owner": "w", "message": f"消息{i}"}
        for i in range(3)
    ]
    polls, acknowledged = [], []

    async def take(run_id):
        polls.append(run_id)
        return list(items) if len(polls) == 1 else []

    async def acknowledge(delivery):
        acknowledged.append(delivery)

    middleware = make_adapter(
        *SteeringHook(take, acknowledge, interrupt_tools=False, take_batch=True).specs()
    )
    agent = _agent()
    before = len(agent.state.context)

    await _reason(middleware, agent)

    assert len(agent.state.context) == before + 1
    text = agent.state.context[-1].content[0].text
    assert text.index("消息0") < text.index("消息1") < text.index("消息2")
    delivery = agent.state.steer_delivery
    assert delivery["message"] == "消息0\n\n消息1\n\n消息2"
    assert [item["queue_id"] for item in delivery["batch"]] == ["q0", "q1", "q2"]
    assert len(acknowledged) == 1 and len(acknowledged[0]["batch"]) == 3

    agent.state.steer_delivery = None
    await _reason(middleware, agent)
    assert agent.state.steer_delivery is None


# ── prepare_main profile passthrough ───────────────────────────────────


# ── background-launched personal run, three steers, one boundary ───────


@pytest.mark.asyncio
async def test_personal_profile_run_takes_three_steers_at_one_boundary(sessions, monkeypatch):
    from core.chat.admission.sequencer import ChatSequencer
    from core.chat.worker import launch as admission

    share_factory(monkeypatch, sessions)
    monkeypatch.setattr(chat_steer_service, "link_request", _no_link)
    monkeypatch.setattr(writer, "xadd_event", _no_link)
    monkeypatch.setattr(writer, "expire_stream", _no_link)
    monkeypatch.setattr(followups, "spawn_suggestions", lambda **_kwargs: None)
    monkeypatch.setattr(compaction, "spawn_prewarm", lambda **_kwargs: None)
    monkeypatch.setattr(
        "core.workspace.files.artifacts.service.persist_artifacts", lambda *_args, **_kwargs: None
    )

    seen = {}

    async def workflow(**kwargs):
        context = kwargs["context"]
        seen["profile"] = (context.get("profile"), context.get("profile_ref"))
        run_id = context["run_id"]
        middleware = make_adapter(*SteeringHook(interrupt_tools=False, take_batch=True).specs())
        agent = SimpleNamespace(
            state=SimpleNamespace(run_id=run_id, context=[], steer_delivery=None)
        )
        yield {"type": "content", "delta": "开始跑命令"}

        async def long_command(**_kwargs):
            for index in range(3):
                await chat_steer_service.put_pending_steer(
                    run_id,
                    {"steer_id": f"pa-{index}", "message": f"追加{index}", "replace_latest": False},
                )
            yield ToolChunk(content=[], state=ToolResultState.SUCCESS)

        results = [
            item
            async for item in middleware.on_acting(
                agent,
                {"tool_call": ToolCallBlock(id="bash", name="Bash", input="{}")},
                long_command,
            )
        ]
        seen["tool_state"] = results[-1].state
        await _reason(middleware, agent)
        seen["injected"] = [item.content[0].text for item in agent.state.context]
        yield {"type": "steer_applied", **agent.state.steer_delivery}
        yield {"type": "content", "delta": "三条都看到了"}
        yield {"type": "meta", "is_markdown": False, "usage": {}}

    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)

    with sessions() as db:
        run = (
            ChatSequencer(db)
            .accept_main_run(
                chat_id="chat-1",
                user_id="user-1",
                user_content="跑 sleep 30; echo done",
                request_payload={"kind": "chat"},
                user_extra_data={"hidden_in_chat": True, "system_wake": "personal_task"},
            )
            .run
        )
    context = {
        "chat_id": "chat-1",
        "user_id": "user-1",
        "chat_mode": "fast",
        "enable_thinking": False,
        "profile": "personal_agent",
        "profile_ref": "task-1",
    }
    started = await start_test_run(
        admission,
        accepted_run=run,
        message="跑 sleep 30; echo done",
        context=context,
        request_payload=False,
    )
    await control.wait_run(started.run_id)

    assert seen["profile"] == ("personal_agent", "task-1")
    assert seen["tool_state"] == ToolResultState.SUCCESS
    assert len(seen["injected"]) == 1
    assert all(f"追加{index}" in seen["injected"][0] for index in range(3))
    with sessions() as db:
        rows = db.query(ChatSteerQueueItem).order_by(ChatSteerQueueItem.steer_seq).all()
        assert [(row.status, row.applied_run_id) for row in rows] == [("applied", run.run_id)] * 3
        assert len({row.applied_operation_seq for row in rows}) == 1
        finished = db.get(ChatRun, run.run_id)
        assert finished.status == "completed"
        snapshot_context = finished.recovery_snapshot["worker_args"]["context"]
        assert (snapshot_context["profile"], snapshot_context["profile_ref"]) == (
            "personal_agent",
            "task-1",
        )
        steer_messages = [
            m
            for m in db.query(ChatMessage).filter(ChatMessage.chat_id == "chat-1").all()
            if (m.extra_data or {}).get("steer")
        ]
        assert [m.content for m in steer_messages] == ["追加0\n\n追加1\n\n追加2"]
        assert len(steer_messages[0].extra_data["steer_queue_ids"]) == 3


def test_batch_handoff_moves_every_waiting_steer_to_the_successor(sessions):
    queue = _queue(sessions, _clock(), ["u1", "u2", "u3"])
    with sessions() as db:
        first = SteerQueue.consume_next_handoff_in_session(
            db, source_run_id="r1", root_run_id="r1", chat_id="chat-1"
        )
        moved = SteerQueue.retarget_waiting(
            db, chat_id="chat-1", from_runs={"r1"}, to_run=first.applied_run_id
        )
        db.commit()
    assert first.message == "u1" and moved == 2
    assert [r.message for r in queue.claim_batch(first.applied_run_id, owner="w")] == ["u2", "u3"]
    assert [r.message for r in queue.list_for_run("r1") if r.status == "accepted"] == []


def test_batch_handoff_frees_steers_the_finished_run_had_leased(sessions):
    queue = _queue(sessions, _clock(), ["u1", "u2", "u3"])
    assert len(queue.claim_batch("r1", owner="gone", lease_seconds=90)) == 3
    with sessions() as db:
        first = SteerQueue.consume_next_handoff_in_session(
            db, source_run_id="r1", root_run_id="r1", chat_id="chat-1"
        )
        moved = SteerQueue.retarget_waiting(
            db, chat_id="chat-1", from_runs={"r1"}, to_run=first.applied_run_id
        )
        db.commit()
    assert first.message == "u1" and moved == 2
    assert [r.message for r in queue.claim_batch(first.applied_run_id, owner="w")] == ["u2", "u3"]
