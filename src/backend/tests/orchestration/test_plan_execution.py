"""What a plan's steps report, record and leave open when they fail or are cancelled."""

import asyncio
from types import SimpleNamespace

import orchestration.plans.execution as execution
import orchestration.plans.progress as progress
import pytest


class _Harness:
    """Runs a two-step plan whose agents follow ``replies``; records every durable write."""

    def __init__(self, monkeypatch, *replies):
        self.replies = list(replies)
        self.steps, self.plans, self.logs, self.closed = [], [], [], []
        self.stop = self.history_fails = False
        self.running = asyncio.Event()
        steps = [
            SimpleNamespace(
                step_id=f"s{n}",
                step_order=n,
                title=f"T{n}",
                description="",
                expected_tools=[],
                expected_skills=[],
                expected_agents=[],
            )
            for n in (1, 2)
        ]
        self.plan = SimpleNamespace(
            status="approved",
            steps=steps,
            extra_data={},
            task_input="task",
            title="plan",
            description="",
            total_steps=2,
        )
        harness = self

        class Service:
            def __init__(self, _db): ...
            def get_plan(self, *_):
                return harness.plan

            def update_plan(self, _id, **changes):
                harness.plans.append(changes.get("status"))

            def update_step(self, step_id, **changes):
                harness.steps.append((step_id, changes["status"]))

        async def in_session(function, *args, **kwargs):
            return function(SimpleNamespace(expunge_all=lambda: None), *args, **kwargs)

        async def off_loop(function, *args):
            if function.__name__ == "session_to_msgs" and harness.history_fails:
                raise RuntimeError("history unreadable")
            return function(*args)

        async def create(_request):
            reply = harness.replies.pop(0)

            async def run(inputs):
                harness.running.set()
                return await reply()

            return SimpleNamespace(state=SimpleNamespace(context=[]), reply=run), [
                f"client-{len(harness.replies)}"
            ]

        async def close(clients):
            harness.closed.extend(clients)

        async def start_log(_record):
            return "log"

        async def finish_log(_id, *, status, **_details):
            harness.logs.append(status)

        for name, value in {
            "PlanService": Service,
            "create_agent_executor": create,
            "close_clients": close,
            "run_in_session": in_session,
            "run_db": off_loop,
            "_HEARTBEAT_S": 0.01,
            "_resolve_plugin_capabilities": lambda _db, _user, skills, mcps: (skills, mcps, []),
            "_load_visible_agents": lambda *_: [],
            "_plan_status": lambda *_: "running",
            "is_run_cancelled": lambda _run: harness.stop,
        }.items():
            for module in (execution, progress):
                if hasattr(module, name):
                    monkeypatch.setattr(module, name, value)
        monkeypatch.setattr(execution.log_writer, "start_subagent_log", start_log)
        monkeypatch.setattr(execution.log_writer, "finish_subagent_log", finish_log)
        monkeypatch.setattr(
            "core.workspace.projects.edition.build_project_ctx_from_chat_id", lambda *_: None
        )
        monkeypatch.setattr(
            "core.ontology.enforcement.runtime_policy.build_user_ontology_runtime",
            lambda **_: (False, {}),
        )

    async def events(self):
        stream = execution.astream_execute_plan("p", "u", run_id="run")
        return [event async for event in stream if event["type"] != "heartbeat"]


async def _done():
    return SimpleNamespace(content="done")


async def test_a_failed_step_is_reported_and_the_plan_goes_on(monkeypatch):
    async def broken():
        raise ValueError("bad reply")

    harness = _Harness(monkeypatch, broken, _done)
    events = await harness.events()

    assert [(e["type"], e.get("status")) for e in events] == [
        ("plan_step_start", None),
        ("plan_step_progress", None),
        ("plan_step_complete", "failed"),
        ("plan_error", None),
        ("plan_step_start", None),
        ("plan_step_progress", None),
        ("plan_step_progress", None),
        ("plan_step_complete", "success"),
        ("plan_complete", "failed"),
    ]
    assert events[3]["error"] == "执行出错: ValueError: bad reply"
    assert harness.steps == [
        ("s1", "running"),
        ("s1", "failed"),
        ("s2", "running"),
        ("s2", "success"),
    ]
    assert harness.plans == ["running", "failed"]
    assert harness.logs == ["failed", "success", "failed"]
    assert harness.closed == ["client-1", "client-0"]


async def test_a_stopped_plan_cancels_the_running_step_and_skips_the_rest(monkeypatch):
    async def until_stopped():
        harness.stop = True
        await asyncio.Event().wait()

    harness = _Harness(monkeypatch, until_stopped, _done)
    events = await asyncio.wait_for(harness.events(), 5)

    assert events[-2] == {
        "type": "plan_step_complete",
        "step_id": "s1",
        "status": "cancelled",
        "summary": "已取消",
    }
    assert (events[-1]["type"], events[-1]["status"]) == ("plan_complete", "cancelled")
    assert harness.steps == [("s1", "running"), ("s1", "skipped"), ("s2", "skipped")]
    assert harness.plans == ["running", "cancelled"]
    assert harness.closed == ["client-1"]


async def test_cancelling_the_worker_stops_the_agent_and_closes_its_clients(monkeypatch):
    outcome = []

    async def working():
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            outcome.append("stopped")
            raise

    harness = _Harness(monkeypatch, working, _done)
    worker = asyncio.create_task(harness.events())
    await asyncio.wait_for(harness.running.wait(), 5)
    worker.cancel()
    with pytest.raises(asyncio.CancelledError):
        await worker
    assert outcome == ["stopped"]
    assert harness.closed == ["client-1"]


async def test_a_step_that_fails_before_its_reply_still_closes_its_clients(monkeypatch):
    harness = _Harness(monkeypatch, _done, _done)
    harness.history_fails = True
    events = await harness.events()
    assert [e["error"] for e in events if e["type"] == "plan_error"] == ["history unreadable"] * 2
    assert harness.closed == ["client-1", "client-0"]
