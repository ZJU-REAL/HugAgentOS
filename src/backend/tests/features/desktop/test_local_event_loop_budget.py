"""The shell marks local mode offline when /health is slow, so bridge work must never delay it."""
from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from core.foundation.harness.capability_errors import CloudUnavailable
from features.desktop.bridge import client as bridge
from features.desktop.bridge import client_state as bridge_client_state
from features.desktop.bridge import identity as bridge_identity
from tests.features.desktop.capabilities._cloud_identity import signed_token


@pytest.fixture(autouse=True)
def _clean_bridge():
    bridge_identity.reset_for_tests()
    yield
    bridge_identity.reset_for_tests()


def test_health_runs_no_sql_and_sends_no_capability_epoch():
    from api.health import router as health_router
    from api.middleware.logging import setup_logging_middleware

    app = FastAPI()
    setup_logging_middleware(app)
    app.include_router(health_router)
    statements = []

    def record(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(Engine, "before_cursor_execute", record)
    try:

        async def probe():
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://local") as client:
                return [await client.get("/health") for _ in range(3)]

        responses = asyncio.run(probe())
    finally:
        event.remove(Engine, "before_cursor_execute", record)
    assert all(r.status_code == 200 for r in responses)
    assert statements == []
    assert all("x-hugagent-capability-epoch" not in r.headers for r in responses)
    assert all(r.headers.get("x-trace-id") for r in responses)


def _token(subject="alice", device="device"):
    return signed_token(u=subject, c="center", d=device)


def test_cloud_bridge_push_waits_off_the_event_loop(monkeypatch):
    """A reconcile holding the account lock must not freeze other requests."""
    from features.desktop.api import capability_bridge

    monkeypatch.setattr("features.desktop.auth.bridge.bridge_enabled", lambda: True)
    monkeypatch.setattr(bridge, "refresh_manifest_async", lambda force=False: None)
    monkeypatch.setattr(bridge, "restore_cached_manifests", lambda st: None)
    monkeypatch.setattr(bridge_identity, "rebuild_identity_views", lambda: None)
    purges = []
    monkeypatch.setattr(bridge_identity, "purge_persisted_state", lambda: purges.append(1))

    app = FastAPI()
    app.include_router(capability_bridge.router)
    app.dependency_overrides[capability_bridge.require_desktop_shell_control] = lambda: None

    @app.get("/health")
    async def health():
        # Reading the live identity must not wait for the held lock either.
        state = bridge_identity.get_state()
        assert bridge_identity.get_identity_state()["user_center_id"] == "center"
        assert bridge_identity.current_credentials(state)
        return {"ok": state["cloud_base"] == "https://cloud.example"}

    bridge_client_state.state = {
        "cloud_base": "https://cloud.example", "token": _token(), "expires_at": time.time() + 600,
    }
    bridge_client_state.state_loaded = True

    held, release = threading.Event(), threading.Event()

    def hold():
        with bridge_client_state.state_lock:
            held.set()
            release.wait(5)

    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://local") as client:
            push = asyncio.create_task(client.post("/v1/desktop/capability/cloud-bridge", json={
                "cloud_base": "https://cloud.example", "token": _token(), "device_id": "device",
            }))
            await asyncio.sleep(0.05)
            started = time.monotonic()
            health = await client.get("/health")
            health_latency = time.monotonic() - started
            assert not push.done(), "push must still be waiting for the held lock"
            release.set()
            return health, health_latency, await push

    worker = threading.Thread(target=hold)
    worker.start()
    assert held.wait(2)
    try:
        health, latency, pushed = asyncio.run(scenario())
    finally:
        release.set()
        worker.join()
    assert health.json() == {"ok": True} and latency < 0.5
    assert pushed.status_code == 200
    assert bridge_identity.get_state()["cloud_base"] == "https://cloud.example"
    assert purges == [], "legacy cleanup runs once at startup, not on every push"


def test_repeated_push_for_same_account_does_no_account_switch_work(monkeypatch):
    calls = []
    monkeypatch.setattr(bridge, "refresh_manifest_async", lambda force=False: calls.append("refresh"))
    monkeypatch.setattr(bridge, "restore_cached_manifests", lambda st: calls.append("restore"))
    monkeypatch.setattr(bridge_identity, "rebuild_identity_views", lambda: calls.append("rebuild"))
    monkeypatch.setattr(bridge_identity, "purge_persisted_state", lambda: calls.append("purge"))

    bridge.set_state("https://cloud.example", _token(), 600, device_id="device")
    assert calls == ["restore", "rebuild", "refresh"]
    calls.clear()
    bridge.set_state("https://cloud.example", _token(), 600, device_id="device")
    assert calls == []


def test_account_switch_clears_old_manifest_before_new_state_is_visible(monkeypatch):
    monkeypatch.setattr(bridge, "refresh_manifest_async", lambda force=False: None)
    monkeypatch.setattr(bridge_identity, "rebuild_identity_views", lambda: None)
    bridge.set_state("https://cloud.example", _token("alice"), 600, device_id="device")
    bridge_client_state.manifest = {"revision": "alice-tools", "servers": []}
    seen = []

    def restore(st):  # runs after the new state is published
        seen.append((bridge_identity.get_state()["token"], bridge_client_state.manifest))

    monkeypatch.setattr(bridge, "restore_cached_manifests", restore)
    bridge.set_state("https://cloud.example", _token("bob"), 600, device_id="device")
    assert seen == [(_token("bob"), None)]


def test_failed_manifest_sync_backs_off_exponentially_to_ten_minutes(monkeypatch):
    state = {"cloud_base": "https://cloud.example", "token": _token(), "expires_at": time.time() + 600}
    bridge_client_state.state, bridge_client_state.state_loaded = state, True

    def fail(st):
        raise RuntimeError("cloud down")

    monkeypatch.setattr(bridge, "sync_tool_manifest_blocking", fail)
    delays = []
    for _ in range(8):
        bridge_client_state.manifest_fetching = True
        bridge.fetch_manifest_blocking(dict(state))
        delays.append(bridge_client_state.manifest_retry_s)
    assert delays == [30.0, 60.0, 120.0, 240.0, 480.0, 600.0, 600.0, 600.0]

    started = []
    monkeypatch.setattr(bridge.threading, "Thread", lambda **kw: SimpleNamespace(start=lambda: started.append(1)))
    monkeypatch.setattr(bridge.time, "monotonic", lambda: bridge_client_state.manifest_ts + 300)
    assert bridge.get_cached_manifest() is None
    assert started == [], "within the 10 min backoff no new sync pass starts"
    monkeypatch.setattr(bridge.time, "monotonic", lambda: bridge_client_state.manifest_ts + 601)
    bridge.get_cached_manifest()
    assert started == [1]


@pytest.mark.parametrize("status", [304, 401])
def test_manifest_reply_resets_backoff_or_revokes_the_session(monkeypatch, status):
    state = {"cloud_base": "https://cloud.example", "token": _token(), "expires_at": time.time() + 600}
    bridge_client_state.state, bridge_client_state.state_loaded = state, True
    bridge_client_state.manifest_retry_s = 600.0
    monkeypatch.setattr(
        "features.desktop.bridge.cloud_http.get",
        lambda *a, **k: SimpleNamespace(status_code=status),
    )
    if status == 304:
        bridge.sync_tool_manifest(dict(state))
        assert bridge_client_state.manifest_retry_s == 0.0 and bridge_identity.get_state()
        return
    with pytest.raises(CloudUnavailable):
        bridge.sync_tool_manifest(dict(state))
    assert bridge_identity.get_state() is None


def test_warmup_reads_each_package_revision_once_per_process(monkeypatch):
    from features.desktop.capabilities import dependency, paths, registry, skill_account, skills, store, warmup

    warmup.reset_for_tests()
    monkeypatch.setattr(warmup, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(paths, "capabilities_enabled", lambda: True)
    state = {"cloud_base": "https://cloud.example", "token": _token(), "expires_at": time.time() + 600}
    bridge_client_state.state, bridge_client_state.state_loaded = state, True
    monkeypatch.setattr(skill_account, "current_local_user_id", lambda: "u1")
    monkeypatch.setattr(skill_account, "current_account_profile", lambda: "acct")
    monkeypatch.setattr(skill_account, "account_authorized_for", lambda uid: True)

    def row(key, revision):
        return SimpleNamespace(kind="skill", key=key, ready=True, enabled=True, profile_id="acct",
                               payload={}, resolved_revision=revision)

    rows = [row("a", "r1"), row("b", "r1")]
    monkeypatch.setattr(registry, "list_installations", lambda **kw: list(rows))
    monkeypatch.setattr(store, "get", lambda kind, profile, key, rev: SimpleNamespace(path=f"/{key}/{rev}"))
    hashed = []
    monkeypatch.setattr(dependency, "component_hash", lambda comp, fresh=False: hashed.append((comp.path, fresh)))
    monkeypatch.setattr(dependency, "skill_definition", lambda path: None)
    monkeypatch.setattr(skills, "resolve_for_user", lambda uid: None)

    warmup.warmup_current_account(state)
    assert sorted(hashed) == [("/a/r1", True), ("/b/r1", True)]
    hashed.clear()
    warmup.warmup_current_account(state)
    assert hashed == [], "a second sync pass re-reads nothing"
    rows[0] = row("a", "r2")  # prepared in this pass
    warmup.warmup_current_account(state)
    assert hashed == [("/a/r2", True)]
    warmup.reset_for_tests()


@pytest.fixture
def model_db(tmp_path):
    from core.foundation.db.engine import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'models.db'}")
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as db:
        yield db
    engine.dispose()


def _topology(token_ref="desktop-capability:acct"):
    return {
        "providers": [{
            "provider_id": "p1", "display_name": "Main", "provider_type": "chat",
            "provider": "openai_compatible",
            "base_url": "https://cloud.example/api/v1/desktop/capability/gateway/models/p1",
            "api_key": token_ref, "model_name": "m", "gateway_group": None,
            "weight": 1, "priority": 0, "extra_config": {"context_length": 8192}, "is_active": True,
        }],
        "role_assignments": [{"role_key": "main_agent", "provider_id": "p1"}],
    }


def test_import_endpoint_keeps_memory_runtime_when_topology_is_unchanged(model_db, monkeypatch):
    from api.routes.v1 import models as models_route
    from core.foundation.db.revisions.model_config_revision import read_revision
    from features.desktop.bridge import model_credentials

    monkeypatch.setattr(model_credentials, "sanitize_import", lambda data: data)
    monkeypatch.setattr(
        "features.desktop.capability.service.is_desktop_shell_control", lambda *a: True
    )
    resets = []
    monkeypatch.setattr(models_route, "_invalidate_model_caches", lambda: resets.append(1))
    request = SimpleNamespace(headers={})

    def push(model="m"):
        topology = _topology()
        topology["providers"][0]["model_name"] = model
        models_route.import_endpoint(
            models_route.ImportRequest(**topology), request, None, model_db
        )

    push()
    assert resets == [1]
    revision = read_revision(model_db)
    push()  # e.g. only the shell's capability token rotated
    assert resets == [1] and read_revision(model_db) == revision
    push("m2")
    assert resets == [1, 1] and read_revision(model_db) != revision
