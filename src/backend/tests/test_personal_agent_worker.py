"""Personal Agent Workers on the core chat runtime.

Runs are real core ChatRuns on a SQLite database: accepted by ChatSequencer and
launched by ``admission.start_run``, with only the asyncio worker left out. A test
plays the run's part by moving it through running to a terminal status.
"""
import json
import time
from types import SimpleNamespace

import pytest
from agentscope.message import TextBlock, ToolCallBlock, ToolResultState
from agentscope.tool._response import ToolChunk
from sqlalchemy import select

from core.foundation.db.models import ChatMessage, ChatRun, ChatSteerQueueItem
from core.foundation.db.models.command import CommandTask
from personal_agent.context import AgentContext
from personal_agent.models import PersonalAssignment, PersonalWorkItem
from tests.orchestration.hook_support import make_adapter
from tests.personal_agent_db_support import patch_pa_db
from tests.test_personal_agent import sessions, personal_agent_on  # noqa: F401
import core.runs.tasks as tasks
import personal_agent.telemetry  # noqa: F401  (its table is created with the others)
from tests.run_support import end_live_run, start_accepted_run


@pytest.fixture
def world(sessions, monkeypatch):  # noqa: F811
    return make_world(sessions, monkeypatch)


def make_world(sessions, monkeypatch):  # noqa: F811
    """An executor whose runs are admitted and launched for real, on the test database."""
    from personal_agent.worker import executor as module
    from personal_agent.worker import activation
    patch_pa_db(
        monkeypatch, sessions,
        "personal_agent.worker.executor", "personal_agent.worker.tools",
        "core.chat.steering.service", "core.workspace.sandbox.commands.store", "personal_agent.computer.computer_wait",
    )

    async def quiet(*args, **kwargs):
        return None
    monkeypatch.setattr("core.chat.steering.service.link_request", quiet)
    # The run is admitted and launched for real; only the asyncio worker that would stream it is left out.
    monkeypatch.setattr(tasks, "register_run_task", lambda run_id, coro, name: coro.close())
    started = []

    async def start(accepted):
        started.append(accepted)
        await activation.start(accepted)

    async def finalize(goal, text, provider_id=None):
        return text.strip()
    monkeypatch.setattr("personal_agent.tasks.runtime.finalize", finalize)
    return SimpleNamespace(executor=module.Executor(start=start), sessions=sessions, started=started, module=module)


def submit(world, goal="Prepare the weekly report", key="one"):
    with world.sessions() as db:
        return AgentContext(db, "owner").tasks.submit(goal, key)["id"]


def steer(world, task_id, text, key):
    with world.sessions() as db:
        AgentContext(db, "owner").tasks.steer(task_id, text, key)


async def launched(world, goal="Prepare the weekly report", key="one"):
    task_id = submit(world, goal, key)
    asg_id = world.executor.claim()
    await world.executor.launch(asg_id)
    run_id = world.started[-1].run.run_id
    running(world, run_id)
    return task_id, asg_id, run_id


def running(world, run_id):
    with world.sessions() as db:
        start_accepted_run(db, run_id)


def end_run(world, run_id, status="completed", reason=None):
    with world.sessions() as db:
        end_live_run(db, run_id, status)
    if reason:
        change(world, ChatRun, run_id, failure_reason=reason)


async def settle(world, asg_id, run_id, status="completed", reason=None):
    end_run(world, run_id, status, reason)
    await world.executor.step(asg_id)


def patch_commands(monkeypatch, stopped):
    class Commands:
        async def cancel(self, tid, user_id, session_id):
            stopped.append(tid)
    monkeypatch.setattr("core.workspace.sandbox.commands.runtime.runtime", Commands())


def empty_chunk():
    return ToolChunk(content=[TextBlock(type="text", text="{}")])


def report(world, task_id, status, summary, question=""):
    from personal_agent.worker.tools import register_report
    tools = []
    register_report(tools, task_id, "owner")
    return tools[0]._func(status, summary, question)


def rows(world, model, **where):
    with world.sessions() as db:
        query = select(model)
        for key, value in where.items():
            query = query.where(getattr(model, key) == value)
        return db.scalars(query).all()


def get(world, model, ident):
    with world.sessions() as db:
        return db.get(model, ident)


def change(world, model, ident, **fields):
    with world.sessions() as db:
        row = db.get(model, ident)
        for key, value in fields.items():
            setattr(row, key, value)
        db.commit()


def run_context(world, run_id):
    with world.sessions() as db:
        return db.get(ChatRun, run_id).recovery_snapshot["worker_args"]["context"]


def command(world, chat_id, run_id, ident="cmd_long", status="running", background=True, notice="none"):
    with world.sessions() as db:
        row = db.get(CommandTask, ident)
        if row is None:
            row = CommandTask(task_id=ident, chat_id=chat_id, user_id="owner", sandbox_session_id="box",
                              source_run_id=run_id, command="sleep 30; echo done", status=status, background=background)
            db.add(row)
        row.status, row.notice_status = status, notice
        if status not in ("starting", "running"):
            row.exit_code = 0
        db.commit()


async def test_a_task_runs_as_a_core_chat_run_of_the_worker_profile_on_its_own_session(world):
    task_id, asg_id, run_id = await launched(world)
    task = get(world, PersonalWorkItem, task_id)
    asg = get(world, PersonalAssignment, asg_id)
    run = get(world, ChatRun, run_id)
    assert (task.status, task.run_id, task.owner) == ("running", asg_id, world.executor.identity)
    assert (asg.status, asg.slot, asg.run_id, asg.chat_id) == ("running", "task", run_id, task.chat_id)
    assert run.chat_id == task.chat_id and run.request_payload["wake_reason"] == "personal_task"
    context = run_context(world, run_id)
    assert (context["profile"], context["profile_ref"], context["automation_run"]) == ("personal_agent", task_id, True)
    assert context["sandbox_session_id"].startswith("pa_box_") and "chat_mode" in context and "enable_thinking" in context
    # The history is the session's own: a hidden brief, then the goal.
    history = world.started[-1].history
    assert "Task ID (<task_id> in the rules): " + task_id in history[0]["content"]
    assert history[-1] == {"role": "user", "content": "Prepare the weekly report"}
    with world.sessions() as db:
        from personal_agent.tasks.task_threads import history as projection
        shown = projection(AgentContext(db, "owner"), task_id)["messages"]
    assert [m["role"] for m in shown] == ["user", "assistant"] and shown[0]["content"] == "Prepare the weekly report"
    assert shown[1]["is_streaming"]


async def test_a_ready_report_settles_the_task_and_ends_the_assignment(world):
    from personal_agent.conversation.message_routing import pending
    task_id, asg_id, run_id = await launched(world)
    await report(world, task_id, "progress", "Collected the numbers")
    assert get(world, PersonalWorkItem, task_id).checkpoint["progress"] == {"summary": "Collected the numbers"}
    await report(world, task_id, "ready", "The report is ready.")
    await world.executor.step(asg_id)
    assert get(world, PersonalWorkItem, task_id).status == "running"  # The run is still live.
    await settle(world, asg_id, run_id)
    task, asg = get(world, PersonalWorkItem, task_id), get(world, PersonalAssignment, asg_id)
    assert (task.status, task.result) == ("completed", "The report is ready.")
    assert (asg.status, asg.ended_reason) == ("ended", "finished")
    with world.sessions() as db:
        assert len(pending(AgentContext(db, "owner"))) == 1  # The agent tells the user in its next turn.


async def test_without_a_report_the_last_reply_is_the_result(world):
    task_id, asg_id, run_id = await launched(world)
    # What the run wrote into its preallocated assistant row.
    change(world, ChatMessage, get(world, ChatRun, run_id).message_id, content="Here is the summary.")
    await settle(world, asg_id, run_id)
    assert get(world, PersonalWorkItem, task_id).result == "Here is the summary."


async def test_a_blocked_report_waits_for_the_answer_which_resumes_the_same_session(world):
    task_id, asg_id, run_id = await launched(world)
    await report(world, task_id, "blocked", "Need the floor", "Which floor?")
    await settle(world, asg_id, run_id)
    task = get(world, PersonalWorkItem, task_id)
    assert (task.status, task.checkpoint["pending_question"]["text"]) == ("waiting", "Which floor?")
    with world.sessions() as db:
        from personal_agent.tasks import task_ops
        svc = AgentContext(db, "owner")
        message = svc.conversation.append(svc.identity.agent(), "user", "The third", None, "answer")
        task_ops.update_task(svc, message, task_id, "The third")
        db.commit()
    assert get(world, PersonalWorkItem, task_id).status == "queued"
    second = world.executor.claim()
    await world.executor.launch(second)
    resumed = world.started[-1]
    assert resumed.chat_id == task.chat_id and resumed.content == "The third"
    assert [m["content"] for m in resumed.history if m["role"] == "user"][-2:] == ["Prepare the weekly report", "The third"]


async def test_three_messages_during_a_long_bash_arrive_at_one_boundary_and_its_end_wakes_the_worker(world):
    from personal_agent.extension import _steering
    from core.chat.worker import command_wakeup
    from core.workspace.sandbox.commands import delivery, store
    task_id, asg_id, run_id = await launched(world)
    chat_id = get(world, PersonalWorkItem, task_id).chat_id
    middleware = make_adapter(*_steering(None).specs())
    agent = SimpleNamespace(state=SimpleNamespace(run_id=run_id, context=[], steer_delivery=None))
    texts = ["Use last week's numbers", "Add a chart", "Send it to Ann"]

    async def bash(**_kwargs):
        # `sleep 30; echo done` passes yield_time_ms and continues in the background.
        command(world, chat_id, run_id)
        for index, text in enumerate(texts):
            steer(world, task_id, text, "u" + str(index))
            await world.executor.step(asg_id)
        yield ToolChunk(content=[TextBlock(type="text", text='{"status": "running"}')], state=ToolResultState.SUCCESS)

    results = [item async for item in middleware.on_acting(
        agent, {"tool_call": ToolCallBlock(id="t", name="Bash", input="{}")}, bash)]
    assert results[-1].state == ToolResultState.SUCCESS  # The issued command is not interrupted.
    before = len(agent.state.context)

    async def model(**_kwargs):
        yield "continued"
    assert [item async for item in middleware.on_reasoning(agent, {}, model)] == ["continued"]
    # One boundary, one injected item, all three in order.
    assert len(agent.state.context) == before + 1
    text = agent.state.context[-1].content[0].text
    assert text.index(texts[0]) < text.index(texts[1]) < text.index(texts[2])
    assert [item["message"] for item in agent.state.steer_delivery["batch"]] == texts
    assert {row.status for row in rows(world, ChatSteerQueueItem, target_run_id=run_id)} == {"claimed"}

    # The reply ends while the command runs: the Assignment keeps its slot and waits.
    await settle(world, asg_id, run_id)
    assert get(world, PersonalAssignment, asg_id).status == "running"
    assert get(world, PersonalWorkItem, task_id).status == "running"
    assert len(rows(world, ChatRun, chat_id=chat_id)) == 1

    # The command finishes: core wakes the Worker session with the Worker profile.
    command(world, chat_id, run_id, status="completed", notice="pending")
    await world.executor.step(asg_id)
    wake = command_wakeup.prepare(
        [row for row in store.pending_notices() if row["chat_id"] == chat_id], "commands"
    )
    woken = get(world, ChatRun, wake)
    assert woken.chat_id == chat_id and woken.request_payload["wake_reason"] == "command_finish"
    assert run_context(world, run_id)["profile"] == "personal_agent"
    delivery.acknowledge(["cmd_long"], wake)
    running(world, wake)
    await world.executor.step(asg_id)
    assert get(world, PersonalAssignment, asg_id).run_id == wake

    await report(world, task_id, "ready", "Report sent to Ann.")
    await settle(world, asg_id, wake)
    assert get(world, PersonalWorkItem, task_id).status == "completed"


async def test_updates_for_an_idle_worker_wake_it_once_with_all_of_them(world):
    task_id, asg_id, run_id = await launched(world)
    command(world, get(world, PersonalWorkItem, task_id).chat_id, run_id)  # Keeps the Assignment open.
    end_run(world, run_id)
    steer(world, task_id, "First change", "u1")
    steer(world, task_id, "Second change", "u2")
    await world.executor.step(asg_id)
    woken = world.started[-1]
    assert woken.run.run_id != run_id and woken.content == "First change\n\nSecond change"
    assert get(world, PersonalAssignment, asg_id).run_id == woken.run.run_id
    running(world, woken.run.run_id)
    await world.executor.step(asg_id)
    assert len(world.started) == 2  # Delivered once.


async def test_input_steered_into_a_run_that_died_comes_back_with_the_retry(world):
    task_id, asg_id, run_id = await launched(world)
    steer(world, task_id, "Use the new template", "u1")
    await world.executor.step(asg_id)
    assert len(rows(world, ChatSteerQueueItem, target_run_id=run_id)) == 1
    await settle(world, asg_id, run_id, "failed", "Error code: 429 - rate limited")
    asg = get(world, PersonalAssignment, asg_id)
    assert asg.status == "running" and asg.retries == 1 and asg.retry_at > time.time() + 10
    change(world, PersonalAssignment, asg_id, retry_at=time.time() - 1)
    await world.executor.step(asg_id)
    retried = world.started[-1]
    assert retried.content == "Use the new template"
    assert "临时故障" in retried.history[-2]["content"]


async def test_transient_failures_retry_three_times_then_the_task_fails(world):
    task_id, asg_id, run_id = await launched(world)
    for attempt in range(3):
        await settle(world, asg_id, run_id, "failed", "503 Service Unavailable")
        change(world, PersonalAssignment, asg_id, retry_at=time.time() - 1)
        await world.executor.step(asg_id)
        run_id = world.started[-1].run.run_id
        assert world.started[-1].content.startswith("继续")
        running(world, run_id)
    await settle(world, asg_id, run_id, "failed", "503 Service Unavailable")
    task = get(world, PersonalWorkItem, task_id)
    assert task.status == "failed" and get(world, PersonalAssignment, asg_id).ended_reason == "failed"


async def test_other_failures_fail_at_once_and_unknown_outcomes_wait_for_the_user(world):
    task_id, asg_id, run_id = await launched(world)
    await settle(world, asg_id, run_id, "failed", "ValueError: bad tool arguments")
    assert get(world, PersonalWorkItem, task_id).status == "failed"
    task_id, asg_id, run_id = await launched(world, "Send the mail", "two")
    end_run(world, run_id)
    change(world, ChatRun, run_id, status="needs_attention")
    await world.executor.step(asg_id)
    task = get(world, PersonalWorkItem, task_id)
    assert (task.status, task.waiting_reason) == ("waiting", "操作结果未知，需核对后继续")


async def test_slots_hold_the_owner_limit_and_a_follow_up_takes_the_extra_slot(world):
    for index in range(4):
        submit(world, "Independent task " + str(index), str(index))
    claimed = [world.executor.claim() for _ in range(3)]
    assert all(claimed) and world.executor.claim() is None  # Per-owner limit.
    # A task that ran before and has a new message from the user.
    earlier = submit(world, "Earlier task", "earlier")
    with world.sessions() as db:
        task = db.get(PersonalWorkItem, earlier)
        db.add(PersonalAssignment(id="pa_asg_old", work_item_id=earlier, agent_id=task.agent_id,
                                  chat_id="pa_chat_task_old", status="ended"))
        db.commit()
    steer(world, earlier, "One more thing", "follow")
    extra = world.executor.claim()
    assert get(world, PersonalAssignment, extra).slot == "follow_up"
    assert get(world, PersonalAssignment, extra).work_item_id == earlier
    assert world.executor.claim() is None  # One extra slot only.


async def test_background_commands_past_the_limit_are_stopped_and_the_task_waits(world, monkeypatch):
    stopped = []
    patch_commands(monkeypatch, stopped)
    task_id, asg_id, run_id = await launched(world)
    command(world, get(world, PersonalWorkItem, task_id).chat_id, run_id)
    await settle(world, asg_id, run_id)
    change(world, PersonalAssignment, asg_id, idle_since=time.time() - world.module.BACKGROUND_LIMIT_S - 1)
    await world.executor.step(asg_id)
    task = get(world, PersonalWorkItem, task_id)
    assert stopped == ["cmd_long"] and task.status == "waiting"
    assert task.checkpoint["killed_commands"] == ["sleep 30; echo done"]
    assert get(world, PersonalAssignment, asg_id).ended_reason == "background_limit"
    with world.sessions() as db:
        AgentContext(db, "owner").tasks.retry(task_id)
    await world.executor.launch(world.executor.claim())
    assert "sleep 30; echo done" in world.started[-1].history[-2]["content"]


async def test_handing_over_releases_the_slot_and_leaves_the_users_process_running_quietly(world):
    task_id, asg_id, run_id = await launched(world)
    chat_id = get(world, PersonalWorkItem, task_id).chat_id
    command(world, chat_id, run_id, ident="cmd_preview")
    await report(world, task_id, "ready", "The preview runs on port 8080.")
    await settle(world, asg_id, run_id)
    assert get(world, PersonalWorkItem, task_id).status == "completed"
    preview = get(world, CommandTask, "cmd_preview")
    assert preview.status == "running" and not preview.background  # Its end will not wake the Worker.


async def test_a_stopped_task_cancels_its_run_and_commands(world, monkeypatch):
    cancelled, stopped = [], []

    async def cancel_run(run_id, *, user_id):
        cancelled.append(run_id)

    monkeypatch.setattr("core.runs.control.cancel_run", cancel_run)
    patch_commands(monkeypatch, stopped)
    task_id, asg_id, run_id = await launched(world)
    command(world, get(world, PersonalWorkItem, task_id).chat_id, run_id)
    with world.sessions() as db:
        AgentContext(db, "owner").tasks.cancel(task_id)
    await world.executor.step(asg_id)
    assert cancelled == [run_id] and stopped == ["cmd_long"]
    assert get(world, PersonalAssignment, asg_id).ended_reason == "stopped"


async def test_recovery_takes_live_runs_over_and_restarts_dead_ones_with_a_note(world):
    from personal_agent.worker.executor import Executor
    live_task, live_asg, live_run = await launched(world)
    dead_task, dead_asg, dead_run = await launched(world, "Second task", "two")
    end_run(world, dead_run, "failed", "worker lost")
    for ident in (live_asg, dead_asg):
        change(world, PersonalAssignment, ident, lease_until=time.time() - 1)
    other = Executor(start=world.executor.start_run)
    other.recover()
    assert get(world, PersonalAssignment, live_asg).owner == other.identity
    assert get(world, PersonalWorkItem, live_task).owner == other.identity
    assert get(world, PersonalAssignment, dead_asg).ended_reason == "restarted"
    dead = get(world, PersonalWorkItem, dead_task)
    assert dead.status == "queued" and dead.checkpoint["recovery_note"]
    await other.launch(other.claim())
    restarted = world.started[-1]
    assert restarted.chat_id == dead.chat_id and "服务重启" in restarted.history[-2]["content"]
    assert "recovery_note" not in get(world, PersonalWorkItem, dead_task).checkpoint


@pytest.fixture
def shell(monkeypatch):
    """Core Bash and the secret files of the personal computer, as recorders; answer() is the text Bash returns."""
    from core.agent.assembly.tools.definitions import function_tool
    seen = SimpleNamespace(calls=[], secrets=[], minted=[], answer=lambda: '{"status": "exited", "exit_code": 0}')

    class Shell:
        def __init__(self, access, loader, source_run_id):
            self.options = {"source_run_id": source_run_id, "sandbox_session_id": access.sandbox_session_id}

        async def run(self, command, timeout, yield_time_ms, run_in_background):
            seen.calls.append((command, yield_time_ms, self.options))
            return json.loads(seen.answer())

        async def write_stdin(self, session_id, chars, yield_time_ms):
            return {}

        def bash_description(self):
            return "默认 60000"

        def write_stdin_description(self):
            return ""

    async def nothing(*args, **kwargs):
        return None

    async def mint(task_id, uid, ttl):
        seen.minted.append(ttl)
        return "pa_cli_" + "s" * 40

    class Provider:
        async def put_secret(self, box, content, user_id=None):
            seen.secrets.append((box, content, user_id))
            return "/tmp/pa-secret-1"
    monkeypatch.setattr("personal_agent.sessions.session_auth.mint", mint)
    monkeypatch.setattr("core.agent.tools.sandbox.bash_tool.ShellSession", Shell)
    monkeypatch.setattr("personal_agent.sessions.session_cli_install.ensure_cli", nothing)
    monkeypatch.setattr("personal_agent.computer.sandbox.get_personal_sandbox_provider", Provider)
    return seen


def bash_tools(task_id, run_id, chat_id, box):
    """The Bash tools a run of the task gets, by name."""
    from personal_agent.worker import tools as worker_tools
    toolkit = []
    worker_tools.register_bash(toolkit, SimpleNamespace(run_id=run_id, chat_id=chat_id, sandbox_session_id=box), None, task_id, "owner")
    return {tool.name: tool for tool in toolkit}


async def test_bash_runs_guarded_in_the_task_folder_with_redacted_credentials(world, shell):
    # The command may print its credential.
    shell.answer = lambda: '{"status": "running", "stdout": "' + shell.secrets[0][1].split("HUGAGENT_API_KEY=")[1].split()[0] + '"}'
    task_id, asg_id, run_id = await launched(world)
    bash = bash_tools(task_id, run_id, "chat", "pa_box_1")["Bash"]
    result = await bash._func("sleep 30; echo done")
    script, yield_ms, options = shell.calls[0]
    assert yield_ms == 5000 and "默认 5000" in bash._func.__doc__
    # The command text is persisted with the command record: the credential only travels in the secret file.
    assert "pa_cli_" not in script and script.startswith(". /tmp/pa-secret-1; rm -f /tmp/pa-secret-1\n")
    secrets = shell.secrets
    assert secrets[0][0].startswith("pa_box_") and "HUGAGENT_API_KEY=pa_cli_" in secrets[0][1] and secrets[0][2] == "owner"
    await bash._func("sleep 30", yield_time_ms=60000)
    assert shell.calls[1][1] == 5000  # A longer wait would keep new input from the Worker.
    assert shell.minted[0] == world.module.BACKGROUND_LIMIT_S + 60  # The credential outlives a background command.
    assert "cd /workspace/work/" + task_id + "\nsleep 30; echo done" in script
    assert options["source_run_id"] == run_id and options["sandbox_session_id"] == "pa_box_1"
    assert "pa_cli_" not in result.content[0].text and "[task credential]" in result.content[0].text
    with world.sessions() as db:
        AgentContext(db, "owner").tasks.cancel(task_id)
    with pytest.raises(PermissionError):
        await bash._func("ls")


@pytest.mark.parametrize("text, waits", [
    ("sleep 50; echo waited", True), ("sleep 5", True), ("sleep 1m && echo ok", True), ("sleep 2; sleep 3; true", True),
    ("sleep 60; echo done-e2e-d", True), ("sleep 2; cat out.txt", False), ("echo $(sleep 5)", False),
    ("sleep 5 & python run.py", False), ("ls", False), ("sleep 5; echo `id`", False),
    # Real scripts that merely start with a short wait still run.
    ("sleep 5\necho checking\ncurl -s http://localhost:8000/health -o out.json\npython3 report.py out.json", False),
    ("sleep 3 && echo ok\nrm -rf build\nnpm run build", False), ("sleep 1; echo x\ngit push origin main", False),
    ("sleep 10; echo waited > file", False),
])
def test_wait_only_commands_are_recognised(text, waits):
    from personal_agent.worker.tools import waits_only
    assert waits_only(text) is waits


def test_wait_check_is_linear_on_long_scripts():
    from personal_agent.worker.tools import waits_only
    started = time.perf_counter()
    assert not waits_only("sleep 1\n" + "echo a\n" * 5000 + "|")
    assert time.perf_counter() - started < 0.5


async def test_a_sleep_that_only_waits_for_a_running_command_is_refused(world, shell, monkeypatch):
    from personal_agent.worker.tools import payload

    async def nothing(*args, **kwargs):
        return None
    monkeypatch.setattr("core.foundation.infra.ephemeral.get_ephemeral_state", lambda: SimpleNamespace(drop=nothing))
    task_id, asg_id, run_id = await launched(world)
    chat_id = "pa_chat_task_" + task_id.removeprefix("pa_task_")
    tools = bash_tools(task_id, run_id, chat_id, "b")
    bash, stdin = tools["Bash"], tools["write_stdin"]
    # Nothing else running: a sleep may be the user's own command.
    await bash._func("sleep 60; echo done")
    assert len(shell.calls) == 1
    command(world, chat_id, run_id)
    refused = payload(await bash._func("sleep 50; echo waited"))
    assert len(shell.calls) == 1 and "cmd_long" in refused["error"] and "End your reply" in refused["next"]
    await bash._func("cat result.txt")  # Real work alongside the running command still runs.
    assert len(shell.calls) == 2
    assert payload(await stdin._func("cmd_long")) == {}  # One look at its output is fine.
    again = payload(await stdin._func("cmd_long", yield_time_ms=3000))
    assert "still running" in again["error"] and "End your reply" in again["next"]
    assert payload(await stdin._func("cmd_long", "y\n")) == {}  # Real input still goes through.
    command(world, chat_id, run_id, status="completed")
    await bash._func("sleep 1")
    assert len(shell.calls) == 3


async def test_telemetry_follows_the_assignment_across_its_core_runs(world):
    from core.foundation.harness.hooks import HookStage, Invocation
    from personal_agent.telemetry import PersonalAssignmentTelemetry, hooks
    task_id, asg_id, _ = await launched(world)
    for run in range(2):
        tool, model, finish = hooks(task_id, asg_id)
        await tool.handler(Invocation.create(run_id="r", stage=HookStage.BEFORE_TOOL, operation_name="Bash",
                                             data={"raw_input": {"command": "ls " + str(run)}}))
        await model.handler(Invocation.create(run_id="r", stage=HookStage.AFTER_MODEL, operation_name="model",
                                              data={"response": {"usage": {"input_tokens": 10, "output_tokens": 2}}}))
        await finish.handler(Invocation.create(run_id="r", stage=HookStage.BEFORE_FINISH, operation_name="agent_reply"))
    [row] = rows(world, PersonalAssignmentTelemetry)
    assert (row.work_item_id, row.run_id, row.steps, row.tool_counts) == (task_id, asg_id, 2, {"Bash": 2})
    assert (row.prompt_tokens, row.completion_tokens) == (20, 4)


async def test_a_superseded_assignment_leaves_its_successors_run_alone(world):
    task_id, a_id, r1 = await launched(world)
    end_run(world, r1)
    with world.sessions() as db:
        task = db.get(PersonalWorkItem, task_id); task.pause("用户暂停了任务"); db.commit()
        task = db.get(PersonalWorkItem, task_id); task.requeue(); db.commit()
    b_id = world.executor.claim()
    await world.executor.launch(b_id)
    r2 = world.started[-1].run.run_id
    running(world, r2)
    s = world.executor.observe(a_id)
    assert s.kind == "stop" and s.run_id == "" and s.commands == []


async def test_a_failed_task_no_longer_wakes_on_its_background_command(world):
    task_id, a_id, r1 = await launched(world)
    asg = get(world, PersonalAssignment, a_id)
    command(world, asg.chat_id, r1)
    await settle(world, a_id, r1, "failed", "BadRequest: context too long")
    assert get(world, PersonalWorkItem, task_id).status == "failed"
    assert get(world, CommandTask, "cmd_long").background is False


async def test_a_crash_before_activation_requeues_instead_of_failing(world):
    task_id, a_id, r1 = await launched(world)
    report(world, task_id, "progress", "half way")
    end_run(world, r1)
    with world.sessions() as db:
        db.get(PersonalAssignment, a_id).status = "ended"
        task = db.get(PersonalWorkItem, task_id); task.pause("x"); task.requeue(); db.commit()
    b_id = world.executor.claim()
    for model, ident in ((PersonalAssignment, b_id), (PersonalWorkItem, task_id)):
        change(world, model, ident, lease_until=0, owner="dead")
    world.executor.recover()
    assert get(world, PersonalAssignment, b_id).ended_reason == "restarted"
    assert get(world, PersonalWorkItem, task_id).status == "queued"


async def test_a_step_that_keeps_failing_fails_the_task(world):
    task_id, a_id, r1 = await launched(world)
    steer(world, task_id, "also use this file", "upd1")
    with world.sessions() as db:
        task = db.get(PersonalWorkItem, task_id)
        task.checkpoint = {**(task.checkpoint or {}), "input_artifact_ids": ["art_deleted"]}; db.commit()
    for _ in range(world.module.STEP_FAILURES - 1):
        with pytest.raises(PermissionError):
            await world.executor.step(a_id)
    await world.executor.step(a_id)
    assert get(world, PersonalAssignment, a_id).status == "ended"
    assert get(world, PersonalWorkItem, task_id).status == "failed"


async def test_a_watched_run_renews_its_lease_now_and_then(world):
    from personal_agent.worker.executor import _LEASE_RENEW_SEC, TASK_LEASE_SEC
    task_id, asg_id, _ = await launched(world)
    leases = lambda: (get(world, PersonalAssignment, asg_id).lease_until, get(world, PersonalWorkItem, task_id).lease_until)
    fresh = leases()
    # Looked at every second: the lease moves only once _LEASE_RENEW_SEC of it are used.
    assert world.executor.observe(asg_id).kind == "wait" and leases() == fresh
    used = time.time() + TASK_LEASE_SEC - _LEASE_RENEW_SEC - 1
    for model, ident in ((PersonalAssignment, asg_id), (PersonalWorkItem, task_id)): change(world, model, ident, lease_until=used)
    assert world.executor.observe(asg_id).kind == "wait"
    assert min(leases()) > used + _LEASE_RENEW_SEC - 1
