"""What an autonomous loop run leaves in the database: message, loop row and operation log."""

import asyncio

import fakeredis.aioredis
import orchestration.loops.driver as driver
import orchestration.loops.run as loops_run
import pytest
from core.foundation.db.models import AgentLoop, ChatMessage, ChatRun, ChatRunOperation
from features.automation.loops import LoopService
from tests.orchestration.conftest import accept_chat_run
from tests.orchestration.recovery_test_support import recovery_env  # noqa: F401 (fixture)


async def _run_loop(sessions, monkeypatch, work, **options):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr("core.runs.events.store.get_redis", lambda **_: redis)
    row = accept_chat_run(
        sessions,
        "run-loop",
        kind="autonomous_loop",
        request_payload={"kind": "autonomous_loop", "loop_id": "loop-1"},
    )
    with sessions() as db:
        db.add(
            AgentLoop(loop_id="loop-1", user_id=row.user_id, chat_id=row.chat_id, status="created")
        )
        db.commit()
        LoopService(db).push_steering("loop-1", "先做首页")
    monkeypatch.setattr(driver, "run_autonomous_loop", work)
    await loops_run._run_autonomous_loop_workflow(
        run_id=row.run_id,
        loop_id="loop-1",
        chat_id=row.chat_id,
        user_id=row.user_id,
        message_id=row.message_id,
        goal_spec={"objective": "建站"},
        budget={"max_iters": "3"},
        model_name="test-model",
        journal_owner="worker",
        **options,
    )
    with sessions() as db:
        loop = db.get(AgentLoop, "loop-1")
        message = db.get(ChatMessage, row.message_id)
        objective = db.get(ChatMessage, f"{row.message_id}_objective")
        operations = [
            op.operation_type
            for op in db.query(ChatRunOperation)
            .filter_by(run_id=row.run_id)
            .order_by(ChatRunOperation.operation_seq)
            if op.operation_type.startswith("loop_")
        ]
        return {
            "run": db.get(ChatRun, row.run_id).status,
            "loop": (loop.status, loop.iteration_count, loop.tokens_spent, loop.workspace_session),
            "message": message
            and (message.content, message.tool_calls, message.usage, message.extra_data),
            "objective": objective and objective.content,
            "operations": operations,
        }


async def _emit_round(emit):
    await emit({"type": "content", "delta": "第一轮"})
    await emit({"type": "tool_call", "tool_id": "t1", "tool_name": "Write", "tool_args": {"a": 1}})
    await emit({"type": "tool_result", "tool_id": "t1", "result": "ok"})
    await emit({"type": "iteration_evaluated", "seq": 1})


_TOOL = {"id": "t1", "name": "Write", "input": {"a": 1}, "status": "success", "output": "ok"}


async def test_a_finished_loop_commits_its_result_and_message(
    recovery_env, monkeypatch
):  # noqa: F811
    seen = {}

    async def work(*, emit, load_ledger, save_ledger, poll_steering, budget, session_id, **_):
        seen.update(
            steering=poll_steering(),
            again=poll_steering(),
            session=session_id,
            iters=budget.max_iters,
        )
        save_ledger({"requirements": [{"id": "R1"}], "iteration": 1})
        seen["ledger"] = load_ledger()["iteration"]
        await _emit_round(emit)
        return driver.LoopResult(
            status="budget_exhausted",
            iterations=1,
            final_score=0.5,
            tokens_spent=7,
            wall_clock_s=1.0,
            history=[
                {
                    "seq": 1,
                    "requirement_id": "R1",
                    "verdict": "continue",
                    "tool_calls": 1,
                    "tokens": 7,
                }
            ],
        )

    state = await _run_loop(recovery_env, monkeypatch, work)
    assert seen == {
        "steering": ["先做首页"],
        "again": [],
        "session": "loop-loop-1",
        "iters": 3,
        "ledger": 1,
    }
    content, tools, usage, extra = state["message"]
    assert content.startswith("第一轮\n\n---\n**") and content.endswith("· 共 1 轮 · 最终分 0.5")
    assert (tools, usage) == ([_TOOL], {"total_tokens": 7})
    assert extra["autonomous_loop"] is True and extra["loop_status"] == "budget_exhausted"
    assert state["run"] == "completed" and state["objective"] == "建站"
    assert state["loop"] == ("budget_exhausted", 1, 7, "loop-loop-1")
    assert state["operations"] == [
        "loop_started_committed",
        "loop_steering_polled",
        "loop_steering_polled",
        "loop_ledger_committed",
        "loop_checkpoint_committed",
        "loop_result_committed",
    ]


@pytest.mark.parametrize(
    ("failure", "run_status"),
    [
        (RuntimeError("driver broke"), "failed"),
        (asyncio.CancelledError(), "cancelled"),
    ],
)
async def test_an_interrupted_loop_keeps_the_message_so_far(
    recovery_env, monkeypatch, failure, run_status
):  # noqa: F811
    async def work(*, emit, **_):
        await _emit_round(emit)
        raise failure

    state = await _run_loop(recovery_env, monkeypatch, work, is_resume=True)
    content, tools, usage, extra = state["message"]
    assert (content, tools, extra["loop_status"]) == ("第一轮", [_TOOL], run_status)
    assert state["run"] == run_status
    assert state["objective"] is None  # a resumed loop does not repeat the user's message
    assert state["operations"][-1] == "loop_partial_message_committed"
