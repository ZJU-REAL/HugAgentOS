"""A batch job's script runs where a Bash command from the same conversation would.

The script is model-written and on the desktop it is a plain host process, so the
whole path is exercised here with only the provider replaced: permission verdict,
ticket, tool, job service, process request.
"""

import base64
import json
from types import SimpleNamespace
from unittest.mock import patch

import core.jobs.notifications as notifications
import core.jobs.owner as owner
import core.jobs.process as process
import core.jobs.state as state
import core.jobs.supervisor as supervisor
import pytest
from agentscope.message import ToolCallBlock
from core.db.models import Job
from core.jobs.store import JobService
from core.jobs.tool_operations import job_operations
from core.llm.tool_permissions.service import ToolPermissionService
from core.sandbox.oslayer import SandboxLaunch
from core.sandbox.permissions.dispatch_models import CURRENT_PERMISSION_TICKET, PermissionRuntime
from core.sandbox.permissions.models import Policy
from core.sandbox.permissions.tool_specs import ToolPermissionRegistry, builtin_tool_permission
from sqlalchemy.orm import sessionmaker
from tests.db_support import memory_engine, share_factory

LAUNCH = SandboxLaunch(backend="test", argv_prefix=("confine",))


class HostProvider:
    """Records what every process of a job was started with."""

    name = "test"
    runs_on_host = True

    def __init__(self):
        self.requests = []

    async def put_file(self, *args, **kwargs):
        pass

    async def get_file(self, *args, **kwargs):
        raise FileNotFoundError

    async def run_to_completion(self, req):
        self.requests.append(req)
        if "base64 -w0" in req.script_content:
            out = base64.b64encode(b"print(1)").decode()
        else:
            out = "PICK http://127.0.0.1:1\n" if "b64decode" in req.script_content else "log"
        return SimpleNamespace(exit_code=0, stdout=out, stderr="")

    async def start_process(self, req, **kwargs):
        self.requests.append(req)
        with state.SessionLocal() as db:
            JobService(db).mark_running(db.query(Job).one().job_id)
        return {"status": "running", "session_id": "p"}

    async def write_stdin(self, sid, **kwargs):
        return {"status": "exited", "exit_code": 3}


@pytest.fixture
def world(monkeypatch, tmp_path):
    engine = memory_engine()
    session = sessionmaker(bind=engine)
    monkeypatch.setattr(state, "SessionLocal", session)
    share_factory(monkeypatch, session)
    monkeypatch.setattr(owner.process_state(), "loop", None)
    monkeypatch.setattr(supervisor.process_state(), "entries", {})
    monkeypatch.delenv("JOB_CALLBACK_URL", raising=False)

    async def no_wake(*args, **kwargs):
        pass

    monkeypatch.setattr(supervisor, "_maybe_wake", no_wake)
    monkeypatch.setattr(notifications, "_maybe_wake", no_wake)
    provider = HostProvider()
    monkeypatch.setattr("core.sandbox.get_sandbox_provider", lambda: provider)
    monkeypatch.setattr(process, "get_sandbox_provider", lambda: provider)
    yield SimpleNamespace(provider=provider, policy=Policy())
    engine.dispose()


async def _run_job(world, *, mode="ask", local=True, ticket=True, confine=LAUNCH, **args):
    """One dispatch as the agent makes it: rule, hold the ticket, run the tool."""
    owner.bind()
    registry = ToolPermissionRegistry()
    registry.register("run_job", builtin_tool_permission("run_job"), source="test")
    service = ToolPermissionService(
        registry,
        PermissionRuntime(
            chat_id=None, user_id="user", interactive=False, approval_available=False,
            approval_mode=mode, sandbox_session_id="session",
        ),
    )
    run_job = job_operations(user_id="user", chat_id=None, sandbox_session_id="session")
    with (
        patch("core.config.local_mode.local_mode_enabled", return_value=local),
        patch("core.harness.registry.local_files.security_for_gate", return_value=([], world.policy)),
        patch("core.harness.registry.local_files.policy_for_gate", return_value=world.policy),
        patch("core.sandbox.permissions.os_gate.confine", return_value=confine),
    ):
        outcome = await service.authorize(
            ToolCallBlock(id="call", name="run_job", input=json.dumps(args))
        )
        if not outcome.proceed:
            return dict(outcome.payload)
        token = CURRENT_PERMISSION_TICKET.set(outcome.ticket if ticket else None)
        try:
            return await run_job(**args)
        finally:
            CURRENT_PERMISSION_TICKET.reset(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["ask", "auto"])
async def test_every_process_of_a_job_carries_the_sandbox(world, mode):
    result = await _run_job(world, mode=mode, script_path="job.py", wait=True)

    # Read the script, probe the callback, run the job, then read its log.
    names = [req.script_name for req in world.provider.requests]
    assert "job_runner.sh" in names and names.count("job_ctl.sh") >= 3, result
    assert all(req.sandbox_launch is LAUNCH for req in world.provider.requests)


@pytest.mark.asyncio
async def test_resuming_a_job_confines_it_too(world):
    first = await _run_job(world, script_path="job.py", wait=True)
    world.provider.requests.clear()

    await _run_job(world, action="resume", job_id=first["job_id"], wait=True)

    started = [r for r in world.provider.requests if r.script_name == "job_runner.sh"]
    assert len(started) == 1
    assert all(req.sandbox_launch is LAUNCH for req in world.provider.requests)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "options, on_host",
    [({"mode": "full"}, True), ({"local": False}, True), ({}, False)],
    ids=["full-access", "cloud", "container-provider"],
)
async def test_a_job_runs_unconfined_only_where_bash_does(world, options, on_host):
    world.provider.runs_on_host = on_host
    await _run_job(world, script_path="job.py", wait=True, **options)
    assert [req.sandbox_launch for req in world.provider.requests if req.sandbox_launch] == []
    assert world.provider.requests


@pytest.mark.asyncio
async def test_a_job_without_a_ticket_starts_nothing(world):
    result = await _run_job(world, ticket=False, script_path="job.py")
    assert result["blocked"] and "票据" in result["error"]
    assert world.provider.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "policy", [Policy(workspace_write="block"), Policy(danger={"network": "block"})]
)
async def test_a_job_that_could_not_report_back_is_refused_up_front(world, policy):
    world.policy = policy
    result = await _run_job(world, script_path="job.py")
    assert result["blocked"] and "批量作业" in result["error"]
    assert world.provider.requests == []


@pytest.mark.asyncio
async def test_the_interpreter_is_ruled_on_like_any_command(world):
    """It is model-supplied shell text, pasted in front of the runner."""
    result = await _run_job(
        world, script_path="job.py", interpreter="rm -rf ~/Documents; python3"
    )
    assert not result.get("ok") and result.get("error"), result
    assert world.provider.requests == []


@pytest.mark.asyncio
async def test_reading_a_job_needs_no_command_verdict(world):
    spec = builtin_tool_permission("run_job")
    runtime = PermissionRuntime(
        chat_id=None, user_id="user", interactive=False, approval_available=False
    )
    for action in ("status", "export", "cancel"):
        intents = spec.resolver({"action": action, "job_id": "job_1"}, runtime)
        assert [i.domain for i in intents] == []
