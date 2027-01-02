"""The callback probe runs once per sandbox instance, and again when that answer may be stale."""

import asyncio

import core.jobs.execution.callback as jobs_callback
import core.jobs.execution.files as files
import core.jobs.execution.supervisor as supervisor
import pytest
from core.jobs import attempts
from core.jobs import constants as job_constants
from core.workspace.sandbox.oslayer.backend import SandboxLaunch
from tests.orchestration.test_job_managed_runtime import Sandbox, start

BASE = "http://backend:8011"


class Probe:
    """Stands in for the sandbox: counts probes and reports the bound sandbox instance."""

    def __init__(self, monkeypatch):
        self.calls = []
        self.instance = "sbx-1"
        self.answer = BASE

        async def fake_bash(cmd, *, session_id, user_id, timeout=60, sandbox_launch=None):
            self.calls.append((session_id, user_id, sandbox_launch))
            return 0, f"PICK {self.answer}\n", ""

        async def instance(session_id):
            return self.instance

        monkeypatch.setattr(jobs_callback, "run_bash", fake_bash)
        monkeypatch.setattr(jobs_callback, "_sandbox_instance", instance)


@pytest.fixture
def probe(monkeypatch, callback_env):
    callback_env(JOB_CALLBACK_URL=None, DEPLOY_PROFILE=None)
    return Probe(monkeypatch)


def resolve(session="s", user="u", sandbox_launch=None):
    return asyncio.run(
        jobs_callback.resolve_callback_base(
            session_id=session, user_id=user, sandbox_launch=sandbox_launch
        )
    )


def test_recreated_sandbox_probes_again(probe):
    resolve()
    probe.instance = "sbx-2"
    probe.answer = "http://frontend/api"

    assert resolve() == "http://frontend/api"
    assert len(probe.calls) == 2
    assert resolve() == "http://frontend/api"
    assert len(probe.calls) == 2


def test_failed_callback_drops_the_base_and_probes_again(probe):
    resolve()
    jobs_callback.forget_callback_base(session_id="s", user_id="u", base=BASE)

    assert resolve() == BASE
    assert len(probe.calls) == 2


def test_confinement_is_part_of_the_key(probe):
    no_network = SandboxLaunch(backend="test", argv_prefix=("confine", "--no-net"))
    resolve()
    resolve(sandbox_launch=no_network)
    resolve(sandbox_launch=SandboxLaunch(backend="test", argv_prefix=("confine", "--no-net")))
    assert len(probe.calls) == 2


def test_explicit_url_bypasses_probe_and_cache(probe, callback_env):
    callback_env(JOB_CALLBACK_URL="http://custom:9000/api/")
    assert resolve() == "http://custom:9000/api"
    assert probe.calls == [] and not jobs_callback._probed


# ── Through the real launch path ────────────────────────────────────────


@pytest.fixture
def jobs(monkeypatch, probe, job_sessions):
    box = Sandbox()

    async def logs(*args, **kwargs):
        return 0, "", ""

    monkeypatch.setattr("core.workspace.sandbox.get_sandbox_provider", lambda: box)
    monkeypatch.setattr(files, "run_bash", logs)
    return box


@pytest.mark.asyncio
async def test_jobs_in_one_sandbox_share_one_probe(jobs, probe):
    first = await start()
    second = await start()
    assert attempts.snapshot(first)["status"] == attempts.snapshot(second)["status"] == "running"
    assert len(probe.calls) == 1
    for jid in (first, second):
        jobs.complete(jid)
        await supervisor.wait(jid)


@pytest.mark.asyncio
async def test_launch_without_callback_probes_again(jobs, probe, monkeypatch):
    first = await start()
    jobs.complete(first)
    await supervisor.wait(first)

    # The sandbox network changed: the runner's first callback never arrives.
    jobs.handshake = False
    monkeypatch.setattr(job_constants, "STARTUP_SECONDS", 0.01)
    with pytest.raises(RuntimeError, match="启动超时"):
        await start()
    assert len(probe.calls) == 1
    assert not jobs_callback._probed

    jobs.handshake = True
    third = await start()
    assert len(probe.calls) == 2
    jobs.complete(third)
    await supervisor.wait(third)
