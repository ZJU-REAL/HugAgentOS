"""The callback probe runs once per sandbox instance, and again when that answer may be stale."""

import asyncio

import core.jobs.callback as jobs_callback
import core.jobs.files as files
import core.jobs.notifications as notifications
import core.jobs.owner as owner
import core.jobs.process as process
import core.jobs.state as state
import core.jobs.supervisor as supervisor
import pytest
from core.jobs import constants as job_constants
from core.sandbox.oslayer.backend import SandboxLaunch
from sqlalchemy.orm import sessionmaker
from tests.db_support import memory_engine, share_factory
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

        monkeypatch.setattr(jobs_callback, "_sbx_bash", fake_bash)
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


def test_probe_runs_once_per_sandbox(probe):
    assert resolve() == BASE
    assert resolve() == BASE
    assert len(probe.calls) == 1

    # Another sandbox (session) has its own network and its own probe.
    assert resolve(session="other") == BASE
    assert len(probe.calls) == 2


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


def test_forgetting_a_different_base_keeps_the_newer_answer(probe):
    resolve()
    jobs_callback.forget_callback_base(session_id="s", user_id="u", base="http://stale")

    resolve()
    assert len(probe.calls) == 1


def test_unknown_sandbox_identity_never_caches(probe):
    probe.instance = None
    resolve()
    resolve()
    assert len(probe.calls) == 2


def test_confinement_is_part_of_the_key(probe):
    no_network = SandboxLaunch(backend="test", argv_prefix=("confine", "--no-net"))
    resolve()
    resolve(sandbox_launch=no_network)
    resolve(sandbox_launch=SandboxLaunch(backend="test", argv_prefix=("confine", "--no-net")))
    assert len(probe.calls) == 2


def test_cache_is_bounded(probe, monkeypatch):
    monkeypatch.setattr(jobs_callback, "CALLBACK_BASE_CACHE_MAX", 2)
    for session in ("a", "b", "c"):
        resolve(session=session)
    assert len(jobs_callback._probed) == 2
    resolve(session="a")  # least recently used, evicted
    assert len(probe.calls) == 4


def test_explicit_url_bypasses_probe_and_cache(probe, callback_env):
    callback_env(JOB_CALLBACK_URL="http://custom:9000/api/")
    assert resolve() == "http://custom:9000/api"
    assert probe.calls == [] and not jobs_callback._probed


def test_candidates_come_from_settings(callback_env):
    callback_env(
        JOB_CALLBACK_URL=None,
        DEPLOY_PROFILE=None,
        BACKEND_INTERNAL_URL="http://api-svc:7000/",
        FRONTEND_INTERNAL_API_URL="http://web-svc/api",
        HOST_GATEWAY_API_URL="http://gateway.internal:3002/api",
        MCP_OAUTH_PUBLIC_BASE_URL="https://agents.example.test/api",
    )
    assert jobs_callback.callback_base_candidates() == [
        "http://api-svc:7000",
        "http://web-svc/api",
        "http://gateway.internal:3002/api",
    ]  # the public API base is never a callback candidate


def test_default_candidates_unchanged(callback_env):
    callback_env(
        JOB_CALLBACK_URL=None,
        DEPLOY_PROFILE=None,
        BACKEND_INTERNAL_URL=None,
        FRONTEND_INTERNAL_API_URL=None,
        HOST_GATEWAY_API_URL=None,
        MCP_OAUTH_PUBLIC_BASE_URL=None,
        PORT="8011",
    )
    assert jobs_callback.callback_base_candidates() == [
        "http://backend:8011",
        "http://frontend/api",
        "http://host.docker.internal:3000/api",
    ]


# ── Through the real launch path ────────────────────────────────────────


@pytest.fixture
def jobs(monkeypatch, probe):
    engine = memory_engine()
    session = sessionmaker(bind=engine)
    monkeypatch.setattr(state, "SessionLocal", session)
    share_factory(monkeypatch, session)
    monkeypatch.setattr(owner.process_state(), "loop", None)
    monkeypatch.setattr(supervisor.process_state(), "entries", {})
    box = Sandbox()
    monkeypatch.setattr(process, "get_sandbox_provider", lambda: box)

    async def no_wake(*args, **kwargs):
        pass

    async def logs(*args, **kwargs):
        return 0, "", ""

    monkeypatch.setattr(files, "_sbx_bash", logs)
    monkeypatch.setattr(supervisor, "_maybe_wake", no_wake)
    monkeypatch.setattr(notifications, "_maybe_wake", no_wake)
    yield box
    engine.dispose()


@pytest.mark.asyncio
async def test_jobs_in_one_sandbox_share_one_probe(jobs, probe):
    first = await start()
    second = await start()
    assert state.snapshot(first)["status"] == state.snapshot(second)["status"] == "running"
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
