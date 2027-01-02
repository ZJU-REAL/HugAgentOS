"""Exercise real lifecycle/state orchestration with only the sandbox transport replaced."""

import asyncio
import json

import core.jobs.execution.files as files
import core.jobs.notifications as notifications
import core.jobs.execution.owner as owner
import core.jobs.execution.process as process
import core.jobs.lifecycle as job_lifecycle
from core.jobs import attempts
import core.jobs.execution.supervisor as supervisor
import pytest
from core.jobs.store import JobService, JobSubmission
from core.workspace.sandbox.providers.base import ProviderDefaults
from core.jobs import constants as job_constants


class Sandbox(ProviderDefaults):
    name = "test"

    def __init__(self):
        self.files = {}
        self.commands = {}
        self.handshake = True
        self.exit_immediately = False
        self.upload_gate = None
        self.transport_error = False

    async def put_file(self, session, path, data, **kwargs):
        if self.upload_gate:
            await self.upload_gate.wait()
        self.files[path] = data

    async def get_file(self, session, path, **kwargs):
        return self.files[path]

    async def start_process(self, req, **kwargs):
        config_path = next(p for p in reversed(self.files) if p.endswith("execution.json"))
        config = json.loads(self.files[config_path])
        jid = config["JOB_ID"]
        command = {"status": "running", "session_id": jid}
        self.commands[jid] = command
        if self.handshake:
            with attempts.SessionLocal() as db:
                JobService(db).mark_running(jid)
        if self.exit_immediately:
            command.update(status="exited", exit_code=127)
        return dict(command)

    async def write_stdin(self, sid, *, chars="", **kwargs):
        command = self.commands[sid]
        if chars:
            command.update(status="exited", exit_code=130)
        if self.transport_error:
            return {"status": "exited", "error": "connection lost"}
        return dict(command)

    def complete(self, jid):
        row = attempts.snapshot(jid)
        execution = row["meta"]["execution"]
        self.files[execution["directory"] + "/lifecycle.final"] = json.dumps(
            {"attempt_id": execution["attempt_id"], "status": "completed"}
        ).encode()
        self.commands[jid].update(status="exited", exit_code=0)


@pytest.fixture
def sandbox(monkeypatch, callback_env, job_sessions):
    box = Sandbox()

    async def logs(*args, **kwargs):
        return 0, "python: startup failed", ""

    callback_env(JOB_CALLBACK_URL="http://test.invalid")
    monkeypatch.setattr("core.workspace.sandbox.get_sandbox_provider", lambda: box)
    monkeypatch.setattr(files, "run_bash", logs)
    return box


async def start(**kwargs):
    owner.bind()
    return await job_lifecycle.start_job(_submission(**kwargs))


def _submission(**kwargs):
    return JobSubmission(
        user_id="user",
        chat_id=None,
        name="test",
        script_path="test.py",
        script_text="pass",
        sandbox_session_id="session",
        **kwargs,
    )


@pytest.mark.asyncio
async def test_worker_loop_exit_does_not_cancel_monitor(sandbox):
    owner.bind()

    async def worker():
        return await job_lifecycle.start_job(_submission())

    jid = await asyncio.to_thread(lambda: asyncio.run(worker()))
    assert attempts.snapshot(jid)["status"] == "running"
    assert not supervisor.process_state().entries[jid].task.done()
    sandbox.complete(jid)
    assert (await job_lifecycle.run_and_wait(jid))["status"] == "completed"


@pytest.mark.asyncio
async def test_missing_handshake_stops_exact_command(sandbox, monkeypatch):
    sandbox.handshake = False
    monkeypatch.setattr(job_constants, "STARTUP_SECONDS", 0.01)
    with pytest.raises(RuntimeError, match="启动超时"):
        await start()
    row = attempts.snapshot(next(iter(sandbox.commands)))
    assert row["status"] == "failed"
    assert row["meta"]["execution"]["phase"] == "exited"


@pytest.mark.asyncio
async def test_cancel_one_job_keeps_other_job_alive_and_can_resume(sandbox):
    first = await start()
    second = await start()
    assert await job_lifecycle.cancel_job(first, user_id="user")
    await job_lifecycle.run_and_wait(first)
    assert sandbox.commands[second]["status"] == "running"
    assert attempts.snapshot(first)["status"] == "cancelled"
    result = await job_lifecycle.resume_job(first, user_id="user")
    assert result["ok"]
    sandbox.complete(first)
    sandbox.complete(second)
    assert (await job_lifecycle.run_and_wait(first))["status"] == "completed"
    assert (await job_lifecycle.run_and_wait(second))["status"] == "completed"


@pytest.mark.asyncio
async def test_transport_failure_does_not_allow_duplicate_resume(sandbox):
    jid = await start()
    sandbox.transport_error = True
    assert (await job_lifecycle.run_and_wait(jid))["status"] == "interrupted"
    result = await job_lifecycle.resume_job(jid, user_id="user")
    assert not result["ok"]
    assert "禁止" in result["error"]


@pytest.mark.asyncio
async def test_cancel_during_upload_never_launches(sandbox):
    owner.bind()
    sandbox.upload_gate = asyncio.Event()
    launching = asyncio.create_task(start())
    for _ in range(50):
        if job_lifecycle.process_state().launches:
            break
        await asyncio.sleep(0.01)
    jid = next(iter(job_lifecycle.process_state().launches))
    cancel = asyncio.create_task(job_lifecycle.cancel_job(jid, user_id="user"))
    await asyncio.sleep(0.05)
    sandbox.upload_gate.set()
    assert await cancel
    result = await asyncio.gather(launching, return_exceptions=True)
    assert isinstance(result[0], RuntimeError)
    assert not sandbox.commands
    assert attempts.snapshot(jid)["status"] == "cancelled"
    assert attempts.snapshot(jid)["meta"]["execution"]["phase"] == "not_started"


@pytest.mark.asyncio
async def test_caller_cancellation_keeps_launch_owned(sandbox):
    owner.bind()
    sandbox.upload_gate = asyncio.Event()
    caller = asyncio.create_task(start())
    for _ in range(50):
        if job_lifecycle.process_state().launches:
            break
        await asyncio.sleep(0.01)
    jid = next(iter(job_lifecycle.process_state().launches))
    caller.cancel()
    await asyncio.gather(caller, return_exceptions=True)
    sandbox.upload_gate.set()
    # The process runs before its launch has handed it to a monitor; wait for the monitor.
    for _ in range(500):
        if jid in supervisor.process_state().entries:
            break
        await asyncio.sleep(0.01)
    sandbox.complete(jid)
    assert (await job_lifecycle.run_and_wait(jid))["status"] == "completed"


@pytest.mark.asyncio
async def test_old_monitor_cancellation_cannot_kill_new_owner(sandbox):
    jid = await start()
    row = attempts.snapshot(jid)
    attempt = row["meta"]["execution"]["attempt_id"]
    task = supervisor.process_state().entries[jid].task
    attempts.save_execution(jid, attempt, owner="another-worker")
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert sandbox.commands[jid]["status"] == "running"
    assert attempts.snapshot(jid)["status"] == "running"


@pytest.mark.asyncio
async def test_expired_lease_is_reattached_without_relaunch(sandbox, monkeypatch):
    from datetime import timedelta

    jid = await start()
    entry = supervisor.process_state().entries[jid]
    attempts.save_execution(
        jid,
        entry.execution.attempt_id,
        owner="dead-worker",
        lease_until=(attempts.now() - timedelta(seconds=1)).isoformat(),
    )
    entry.task.cancel()
    await asyncio.gather(entry.task, return_exceptions=True)

    async def recover(row):
        assert row["job_id"] == jid
        return entry.execution

    monkeypatch.setattr(process, "recover", recover)
    assert await job_lifecycle.reap_orphan_jobs() == 1
    assert len(sandbox.commands) == 1
    sandbox.complete(jid)
    assert (await job_lifecycle.run_and_wait(jid))["status"] == "completed"


@pytest.mark.asyncio
async def test_slow_progress_notification_does_not_block_budget(sandbox, monkeypatch):
    entered = asyncio.Event()

    async def slow(*args, **kwargs):
        entered.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(notifications, "wake_on_progress", slow)
    jid = await start(budget={"max_seconds": 2}, start_params={"progress_wake_sec": 0.001})
    result = await asyncio.wait_for(job_lifecycle.run_and_wait(jid), 5)
    assert entered.is_set()
    assert result["status"] == "failed"
    await supervisor.shutdown()


@pytest.mark.asyncio
async def test_cancel_lost_ownership_never_confirms_exit(sandbox, monkeypatch):
    jid = await start()
    entry = supervisor.process_state().entries[jid]
    supervisor.process_state().entries.pop(jid)

    async def recover(row):
        attempts.save_execution(jid, entry.execution.attempt_id, owner="other-canceller")
        return entry.execution

    monkeypatch.setattr(process, "recover", recover)
    with pytest.raises(RuntimeError, match="无法确认"):
        await job_lifecycle.cancel_job(jid, user_id="user")
    assert sandbox.commands[jid]["status"] == "running"
    assert attempts.snapshot(jid)["meta"]["execution"]["phase"] != "exited"
    assert not (await job_lifecycle.resume_job(jid, user_id="user"))["ok"]
    entry.task.cancel()
    await asyncio.gather(entry.task, return_exceptions=True)


@pytest.mark.asyncio
async def test_local_cancel_timeout_has_structured_conflict(sandbox, monkeypatch):
    from types import SimpleNamespace

    from api.routes.v1 import jobs
    from fastapi import HTTPException

    jid = await start()

    async def timeout():
        raise asyncio.TimeoutError()

    monkeypatch.setattr(supervisor.process_state().entries[jid].execution, "stop", timeout)
    with pytest.raises(HTTPException) as err:
        await jobs.cancel_job(jid, user=SimpleNamespace(user_id="user"))
    assert err.value.status_code == 409
    sandbox.complete(jid)
    await job_lifecycle.run_and_wait(jid)
