"""Late user instructions remain part of a scheduled conversation's outcome."""
from tests.orchestration.automation_test_support import execute_queued

import asyncio

import core.agent.turn.main_turn as runner
import core.chat.worker.ending.handoff as handoff
from core.runs import control
import pytest
from features.automation.service import AutomationService
from core.chat.steering.queue import SteerQueue
from orchestration.automations.automation_scheduler import AutomationScheduler

pytest_plugins = ["tests.orchestration.test_automation_live_conversations"]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["complete", "stop", "shutdown"])
async def test_scheduled_outcome_follows_the_main_executor_handoff(live_env, monkeypatch, outcome):
    factory, _, task_id = live_env
    entered, release = asyncio.Event(), asyncio.Event()
    runs = []

    async def workflow(*, context, **kwargs):
        runs.append(context["run_id"])
        if len(runs) == 1:
            yield {"type": "content", "delta": "Original"}
            # Accepted after the last workflow boundary: the main executor
            # must carry this instruction to its existing successor mechanism.
            SteerQueue(factory).accept(
                target_run_id=context["run_id"],
                chat_id=context["chat_id"],
                user_id="owner",
                steer_id="late-instruction",
                message="Revised",
            )
        else:
            entered.set()
            await release.wait()
            yield {"type": "content", "delta": "Revised final result"}
        yield {"type": "meta", "usage": {}}

    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)
    scheduler = AutomationScheduler()
    executing = asyncio.create_task(execute_queued(scheduler, task_id, "owner"))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await asyncio.sleep(0.2)
        assert not executing.done(), "The original result must not settle the scheduled task"
        assert handoff.get_successor_run(runs[0], user_id="owner").run_id == runs[1]
        with factory() as db:
            assert AutomationService(db).get_task_runs(task_id, "owner")[0].status == "running"
        if outcome == "complete":
            release.set()
        elif outcome == "stop":
            await control.cancel_run(runs[1], user_id="owner")
        elif outcome == "shutdown":
            executing.cancel()
        if outcome == "shutdown":
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(executing, 5)
        else:
            await asyncio.wait_for(executing, 5)
        with factory() as db:
            scheduled = AutomationService(db).get_task_runs(task_id, "owner")[0]
            if outcome == "complete":
                assert scheduled.status == "success"
                assert scheduled.result_summary == "Revised final result"
            elif outcome == "shutdown":
                assert scheduled.status == "running"
                assert control.get_run(runs[1]).status == "running"
            else:
                assert scheduled.status == "failed"
                assert control.get_run(runs[1]).status == "cancelled"
                assert control.get_active_run_for_chat(scheduled.chat_id, "owner") is None
    finally:
        release.set()
        if not executing.done():
            executing.cancel()
            await asyncio.gather(executing, return_exceptions=True)
