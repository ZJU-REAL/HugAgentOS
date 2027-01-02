"""Conversation resource lifecycle: warming never duplicates the first open."""
import asyncio
from pathlib import Path
from types import SimpleNamespace
import pytest
import httpx
import core.foundation.db.engine as db_engine
from core.foundation.db.models import ChatSession
from core.capabilities.plugin_resources import installation
from core.capabilities.plugin_resources.workers import admission
from core.capabilities.plugin_resources.workers import service
from core.capabilities.plugin_resources.workers.reservation import WorkerRequest
import core.workspace.sandbox.processes.interactive as interactive
from core.workspace.sandbox import factory
from tests.db_support import share_factory

HTTPClient = httpx.AsyncClient

@pytest.fixture
def test_database_url(tmp_path):
    return "sqlite:///" + str(tmp_path / "prewarm.db")

@pytest.fixture
def runtime(db_session, monkeypatch):
    from sqlalchemy.orm import sessionmaker

    monkeypatch.setenv("PLUGIN_RESOURCE_SECRET_KEY", "isolated-prewarm-fixture")
    # Reconcile and close run on sessions of their own (core.foundation.db.threads).
    share_factory(monkeypatch, sessionmaker(bind=db_session.bind))
    db_session.add(ChatSession(chat_id="warm-chat", user_id="warm-user", title="warm"))
    db_session.commit()
    module = {"id": "browser", "resource": {"entry": "runtime", "callable": "worker:main", "prewarm": True}}
    selected = installation.Installation("warm-install", "rev-1", "browser", {"contributes": {"modules": [module]}}, Path("/fixture"))
    monkeypatch.setattr(installation, "resolve", lambda *a, **k: selected)
    launches = []
    async def launch(provider, selected, module, user_id, chat_id, config):
        launches.append(config)
        return {"url": "http://fixture", "headers": {}, "sandbox_id": "sandbox-1", "provider": "fixture", "process_id": "process-1"}
    async def identity(chat_id):
        return "sandbox-1"
    provider = SimpleNamespace(name="fixture", mounts_file_spaces=True, prewarms_resources=False, current_sandbox_id=identity)
    monkeypatch.setattr(interactive, "launch", launch)
    monkeypatch.setattr(factory, "get_sandbox_provider", lambda: provider)
    async def request(*a, **k):
        return {"closed": False}
    monkeypatch.setattr(service, "request", request)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: HTTPClient(
        **kwargs, transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"closed": False}))))
    return db_session, launches, selected, provider

@pytest.fixture
def routed(runtime, monkeypatch):
    """The browser plugin installed for the user, behind the session router that warms it."""
    from core.foundation.db.models import InstalledPlugin
    from features.desktop.capabilities import device_catalog
    db, launches, selected, provider = runtime
    db.add(InstalledPlugin(install_id=selected.install_id, slug=selected.slug, name="Browser", owner_user_id="warm-user",
        ui_contributions=selected.ui))
    db.commit()
    monkeypatch.setattr(device_catalog, "active", lambda: False)
    return db, launches, provider

async def test_first_open_adopts_warm_worker_once(runtime):
    db, launches, _, _ = runtime
    warm = await admission.create(WorkerRequest("browser", "browser", "warm-user", "warm-chat", prewarm=True))
    assert warm["status"] == "warm"
    opened = await admission.create(WorkerRequest("browser", "browser", "warm-user", "warm-chat"))
    assert opened["resource_id"] == warm["resource_id"]
    assert opened["status"] == "active"
    again = await admission.create(WorkerRequest("browser", "browser", "warm-user", "warm-chat"))
    assert again["resource_id"] != warm["resource_id"]
    assert len(launches) == 2

async def test_open_joins_inflight_warm_start(runtime, monkeypatch):
    db, launches, _, _ = runtime
    entered, release = asyncio.Event(), asyncio.Event()
    original = interactive.launch
    async def slow_launch(*args):
        entered.set()
        await release.wait()
        return await original(*args)
    monkeypatch.setattr(interactive, "launch", slow_launch)
    warming = asyncio.create_task(admission.create(WorkerRequest("browser", "browser", "warm-user", "warm-chat", prewarm=True)))
    await entered.wait()
    # A second request, on sessions of its own, observes the committed start reservation.
    opened = asyncio.create_task(admission.create(WorkerRequest("browser", "browser", "warm-user", "warm-chat")))
    await asyncio.sleep(0.1)
    assert not opened.done()
    release.set()
    warm, active = await asyncio.gather(warming, opened)
    assert warm["resource_id"] == active["resource_id"]
    assert len(launches) == 1

async def test_router_starts_warm_worker_in_background_and_close_reclaims_it(routed, monkeypatch):
    from core.capabilities.plugin_resources import store
    from core.workspace.sandbox.sessions.router import SessionSandboxRouter
    db, launches, provider = routed
    ensured, entered, release = [], asyncio.Event(), asyncio.Event()
    original = interactive.launch
    async def launch(*args):
        entered.set()
        await release.wait()
        return await original(*args)
    async def ensure(*args):
        ensured.append(args)
    async def close(*args):
        pass
    provider.ensure_user_workspace = ensure
    provider.close_session = close
    monkeypatch.setattr(interactive, "launch", launch)
    router = SessionSandboxRouter(provider)
    await asyncio.wait_for(router.ensure_user_workspace("warm-chat", "warm-user"), 1)
    await asyncio.wait_for(entered.wait(), 1)
    assert ensured and not launches
    release.set()
    for _ in range(100):
        await asyncio.sleep(0.01)
        with db_engine.SessionLocal() as check:
            rows = check.query(store.PluginResource).filter_by(status="warm").all()
            if rows:
                resource_id = rows[0].resource_id
                break
    else:
        pytest.fail("background worker never became ready")
    assert len(launches) == 1
    await router.close_session("warm-chat")
    with pytest.raises(Exception) as expired:
        service.authorized(db, resource_id, "warm-user")
    assert expired.value.status_code == 410

async def test_warm_is_private_and_counts_against_quota(runtime, monkeypatch):
    from fastapi import HTTPException
    db, launches, _, _ = runtime
    monkeypatch.setenv("PLUGIN_RESOURCE_MAX_PER_USER", "1")
    warm = await admission.create(WorkerRequest("browser", "browser", "warm-user", "warm-chat", prewarm=True))
    with pytest.raises(HTTPException) as unavailable:
        service.authorized(db, warm["resource_id"], "warm-user")
    assert unavailable.value.status_code == 410
    db.add(ChatSession(chat_id="second-chat", user_id="warm-user", title="Second"))
    db.commit()
    with pytest.raises(HTTPException) as limited:
        await admission.create(WorkerRequest("browser", "browser", "warm-user", "second-chat"))
    assert limited.value.status_code == 429
    assert len(launches) == 1
    active = await admission.create(WorkerRequest("browser", "browser", "warm-user", "warm-chat"))
    assert active["resource_id"] == warm["resource_id"]

async def test_checkpoint_opens_its_own_worker_and_never_consumes_blank_warm(runtime):
    from core.capabilities.plugin_resources import store
    from core.capabilities.plugin_resources.crypto import encrypt_secret
    db, launches, selected, _ = runtime
    warm = await admission.create(WorkerRequest("browser", "browser", "warm-user", "warm-chat", prewarm=True))
    db.add(store.PluginResourceCheckpoint(checkpoint_id="saved", user_id="warm-user",
        install_id=selected.install_id, name="Saved", state_enc=encrypt_secret('{"cookies":[]}')))
    db.commit()
    restored = await admission.create(WorkerRequest("browser", "browser", "warm-user", "warm-chat", checkpoint_id="saved"))
    assert restored["resource_id"] != warm["resource_id"]
    assert launches[-1]["checkpoint"] == {"cookies": []}

@pytest.mark.parametrize("change", ["expired", "sandbox", "revision"])
async def test_invalid_warm_is_never_reused(runtime, monkeypatch, change):
    from core.capabilities.plugin_resources import store
    db, launches, selected, provider = runtime
    warm = await admission.create(WorkerRequest("browser", "browser", "warm-user", "warm-chat", prewarm=True))
    if change == "expired":
        db.get(store.PluginResource, warm["resource_id"]).expires_at = 0
        db.commit()
    elif change == "sandbox":
        async def identity(chat):
            return "sandbox-2"
        provider.current_sandbox_id = identity
    else:
        newer = installation.Installation(selected.install_id, "rev-2", selected.slug, selected.ui, selected.package)
        monkeypatch.setattr(installation, "resolve", lambda *a, **kw: newer)
    active = await admission.create(WorkerRequest("browser", "browser", "warm-user", "warm-chat"))
    assert active["resource_id"] != warm["resource_id"]
    assert len(launches) == 2

async def test_revoked_chat_during_prewarm_cannot_publish_ready_worker(runtime, monkeypatch):
    from fastapi import HTTPException
    db, _, _, provider = runtime
    cancelled = []
    original = interactive.launch
    async def launch(*args):
        descriptor = await original(*args)
        db.get(ChatSession, "warm-chat").user_id = "another-owner"
        db.commit()
        return descriptor
    async def write(*args, **kwargs):
        cancelled.append(kwargs["chars"])
    provider.write_stdin = write
    monkeypatch.setattr(interactive, "launch", launch)
    with pytest.raises(HTTPException) as denied:
        await admission.create(WorkerRequest("browser", "browser", "warm-user", "warm-chat", prewarm=True))
    assert denied.value.status_code == 403
    assert cancelled == ["\x03"]

async def test_initial_managed_start_cancellation_retains_handle_until_cleanup(tmp_path, monkeypatch):
    from core.workspace.sandbox.processes import interactive_confinement as confinement
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "worker.py").write_text("def main(config): pass")
    selected = installation.Installation("install", "rev", "browser", {}, tmp_path)
    module = {"resource": {"entry": "runtime", "callable": "worker:main"}}
    entered, release = asyncio.Event(), asyncio.Event()
    cleaned = []
    async def start(req, yield_time_ms):
        entered.set()
        await release.wait()
        return {"session_id": "owned-start", "output": ""}
    async def write(handle, **kwargs):
        cleaned.append((handle, kwargs["chars"]))
    provider = SimpleNamespace(runs_on_host=False, start_process=start, write_stdin=write)
    monkeypatch.setattr(confinement, "launch_policy", lambda *a: {})
    task = asyncio.create_task(interactive.launch(provider, selected, module, "owner", "chat", {"token": "fixture-only"}))
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cleaned == [("owned-start", "\x03")]

async def test_close_fence_blocks_readmission_until_provider_close_finishes(routed):
    from core.capabilities.plugin_resources.workers import prewarm
    from core.workspace.sandbox.sessions.router import SessionSandboxRouter
    _, launches, provider = routed
    entered, release = asyncio.Event(), asyncio.Event()
    async def close(chat):
        entered.set()
        await release.wait()
    provider.close_session = close
    task = asyncio.create_task(SessionSandboxRouter(provider).close_session("warm-chat"))
    await entered.wait()
    prewarm.schedule(provider, "warm-chat", "warm-user", "sandbox-1")
    await asyncio.sleep(.05)
    assert not launches
    release.set()
    await task

async def test_replacement_launch_can_retire_old_processes_without_cancelling_itself():
    from core.workspace.sandbox.processes.sessions import ProcessSessions
    sessions = ProcessSessions()
    stopped = []
    class Handle:
        async def poll(self):
            return "", "", None
        async def close(self):
            stopped.append(self)
        async def interrupt(self):
            pass
    old_handle, new_handle = Handle(), Handle()
    async def old():
        return old_handle
    await sessions.start(old, ("chat", "owner"), yield_time_ms=0)
    async def replace():
        await sessions.close_owner("chat")
        return new_handle
    current = await asyncio.wait_for(sessions.start(replace, ("chat", "owner"), yield_time_ms=0), 1)
    assert current["status"] == "running"
    assert old_handle in stopped and new_handle not in stopped
    await sessions.close_all()
    assert new_handle in stopped

@pytest.mark.parametrize("sandbox,stale", [(None, False), ("other", False), ("bound", True)])
def test_background_binding_rejects_changed_sandbox_and_resets_after_failure(sandbox, stale):
    from core.workspace.sandbox.sessions.registry import bind
    from core.workspace.sandbox.sessions.registry import require_available
    from core.workspace.sandbox.errors import SandboxError
    with pytest.raises(SandboxError):
        with bind("bound"):
            require_available(sandbox, stale=stale)
    # A normal foreground operation can allocate a replacement after this scope.
    require_available(None, stale=True)

async def test_failed_warm_shutdown_reports_sandbox_dirty(runtime, monkeypatch):
    from core.capabilities.plugin_resources.workers import prewarm
    db, _, _, _ = runtime
    await admission.create(WorkerRequest("browser", "browser", "warm-user", "warm-chat", prewarm=True))
    db.commit()
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: HTTPClient(
        **kwargs, transport=httpx.MockTransport(lambda request: httpx.Response(503))))
    assert await prewarm.stop("warm-chat") is False

def test_only_plugins_that_prewarm_are_resolved(routed, monkeypatch):
    from core.capabilities.plugin_resources.workers import prewarm
    from core.foundation.db.models import InstalledPlugin
    db, _, _ = routed
    db.add(InstalledPlugin(install_id="plain@global", slug="plain", name="Plain", ui_contributions={"contributes": {}}))
    db.commit()
    resolved, resolve = [], installation.resolve
    monkeypatch.setattr(installation, "resolve", lambda db, slug, *a: resolved.append(slug) or resolve(db, slug, *a))
    assert prewarm._prewarm_targets(db, "warm-chat", "warm-user") == [("browser", "browser", "warm-install")]
    assert resolved == ["browser"]
