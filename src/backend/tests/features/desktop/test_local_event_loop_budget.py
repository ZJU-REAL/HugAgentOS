"""The desktop local backend must answer /health promptly while bridge work runs.

The shell probes ``/health`` every few seconds and marks local mode offline when it
is slow. These tests pin the properties that keep it fast: no SQL on the request
path, shell pushes off the event loop, and repeated pushes/imports that carry
nothing new doing no work.
"""
from __future__ import annotations

import asyncio
import threading
import time
from contextlib import nullcontext
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from features.desktop.bridge import client as bridge
from features.desktop.bridge import client_state as bridge_client_state
from features.desktop.bridge import identity as bridge_identity


@pytest.fixture(autouse=True)
def _clean_bridge():
    bridge_identity.reset_for_tests()
    yield
    bridge_identity.reset_for_tests()


# ── /health ─────────────────────────────────────────────────────────────────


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


# ── shell pushes ────────────────────────────────────────────────────────────


def _token(subject="alice", device="device"):
    import base64
    import json

    claims = base64.urlsafe_b64encode(
        json.dumps({"u": subject, "c": "center", "d": device}).encode()
    ).decode().rstrip("=")
    return f"dcap2.{claims}.sig"


def test_get_state_does_not_wait_for_a_held_state_lock():
    bridge_client_state.state = {
        "cloud_base": "https://cloud.example", "token": _token(), "expires_at": time.time() + 600,
    }
    bridge_client_state.state_loaded = True
    held, release = threading.Event(), threading.Event()

    def hold():
        with bridge_client_state.state_lock:
            held.set()
            release.wait(5)

    worker = threading.Thread(target=hold)
    worker.start()
    try:
        assert held.wait(2)
        started = time.monotonic()
        assert bridge_identity.get_state()["cloud_base"] == "https://cloud.example"
        assert bridge_identity.get_identity_state()["user_center_id"] == "center"
        assert bridge_identity.current_credentials(bridge_client_state.state)
        assert time.monotonic() - started < 0.5
    finally:
        release.set()
        worker.join()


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
        return {"ok": True}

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
    assert health.status_code == 200 and latency < 0.5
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


def test_startup_purges_legacy_bridge_state_once_on_desktop(monkeypatch):
    from api.startup import runtime

    purges = []
    monkeypatch.setattr(bridge_identity, "purge_persisted_state", lambda: purges.append(1))
    monkeypatch.setattr("features.desktop.auth.bridge.bridge_enabled", lambda: False)
    asyncio.run(runtime._startup_purge_desktop_bridge())
    assert purges == []
    monkeypatch.setattr("features.desktop.auth.bridge.bridge_enabled", lambda: True)
    asyncio.run(runtime._startup_purge_desktop_bridge())
    assert purges == [1]
    # The request path no longer purges lazily.
    bridge_identity.get_state()
    assert purges == [1]


# ── manifest retry backoff ──────────────────────────────────────────────────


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


def test_successful_manifest_sync_resets_backoff(monkeypatch):
    state = {"cloud_base": "https://cloud.example", "token": _token(), "expires_at": time.time() + 600}
    bridge_client_state.state, bridge_client_state.state_loaded = state, True
    bridge_client_state.manifest = {"revision": "r1", "servers": []}
    bridge_client_state.manifest_retry_s = 600.0
    monkeypatch.setattr(
        "features.desktop.bridge.cloud_http.get",
        lambda *a, **k: SimpleNamespace(status_code=304),
    )
    bridge.sync_tool_manifest(dict(state))
    assert bridge_client_state.manifest_retry_s == 0.0


# ── 304: nothing to publish ─────────────────────────────────────────────────


def _forbid(*_a, **_k):
    raise AssertionError("a 304 must not rewrite intent rows or the cache file")


def test_unchanged_definition_manifest_skips_upserts_and_cache_write(monkeypatch):
    from features.desktop.bridge import bundles, manifest_cache
    from features.desktop.capabilities import manifest_order, registry

    state = {"cloud_base": "https://cloud.example", "token": _token()}
    monkeypatch.setattr(bridge_identity, "account_scope", lambda st: nullcontext())
    monkeypatch.setattr(registry, "upsert", _forbid)
    monkeypatch.setattr(registry, "mark_removed", _forbid)
    monkeypatch.setattr(manifest_cache, "save", _forbid)
    ready = SimpleNamespace(key="a1", ready=True, content_hash="h", resolved_revision=None)
    pending = SimpleNamespace(key="a2", ready=False, content_hash="h2", resolved_revision=None)
    monkeypatch.setattr(registry, "list_installations", lambda **kw: [ready, pending])
    monkeypatch.setattr(bundles, "revision_for_hash", lambda h: "rev-" + h)
    ready.resolved_revision = "rev-h"
    prepared = []
    monkeypatch.setattr(bundles, "_prepare", lambda kind, st, inst: prepared.append(inst.key))

    kind = "agent"
    manifest = {"revision": "r1", "entries": [{"agent_id": "a1"}, {"agent_id": "a2"}]}
    ticket = manifest_order.begin(kind, bridge_identity.require_account_profile(state))
    snapshot = manifest_order.stamp(manifest, ticket, not_modified=True)
    assert bundles._reconcile(kind, snapshot, state) == 1
    assert prepared == ["a2"], "only unfinished packages are retried"


def test_unchanged_skill_manifest_skips_upserts_and_cache_write(monkeypatch):
    from features.desktop.bridge import manifest_cache, skills
    from features.desktop.capabilities import manifest_order, registry

    state = {"cloud_base": "https://cloud.example", "token": _token()}
    monkeypatch.setattr(bridge_identity, "account_scope", lambda st: nullcontext())
    monkeypatch.setattr(registry, "upsert", _forbid)
    monkeypatch.setattr(registry, "mark_removed", _forbid)
    monkeypatch.setattr(manifest_cache, "save", _forbid)
    rows = [
        SimpleNamespace(key="s1", install_id="i1", ready=True, payload={}),
        SimpleNamespace(key="s2", install_id="i2", ready=False, payload={}),
        SimpleNamespace(key="gone", install_id="i3", ready=False, payload={}),
    ]
    monkeypatch.setattr(registry, "list_installations", lambda **kw: rows)
    manifest = {"revision": "r1", "skills": [{"skill_id": "s1"}, {"skill_id": "s2"}]}
    ticket = manifest_order.begin("skill", bridge_identity.require_account_profile(state))
    snapshot = manifest_order.stamp(manifest, ticket, not_modified=True)
    assert skills._reconcile_intent(snapshot, state) == ["i2"]


# ── Windows warm-up ─────────────────────────────────────────────────────────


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


# ── model import ────────────────────────────────────────────────────────────


@pytest.fixture
def model_db(tmp_path):
    from core.db.engine import Base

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


def test_reimporting_same_topology_is_a_no_op(model_db):
    from core.db.model_config_revision import read_revision
    from core.models.repository import get_provider, import_all

    assert import_all(model_db, _topology())["changed"] is True
    revision = read_revision(model_db)
    updated = get_provider(model_db, "p1").updated_at
    result = import_all(model_db, _topology())
    assert result == {"imported_providers": 1, "imported_roles": 1, "changed": False}
    assert read_revision(model_db) == revision
    assert get_provider(model_db, "p1").updated_at == updated

    changed = _topology()
    changed["providers"][0]["model_name"] = "m2"
    assert import_all(model_db, changed)["changed"] is True
    assert read_revision(model_db) != revision


def test_import_endpoint_keeps_memory_runtime_when_topology_is_unchanged(model_db, monkeypatch):
    from api.routes.v1 import models as models_route
    from features.desktop.bridge import model_credentials

    monkeypatch.setattr(model_credentials, "sanitize_import", lambda data: data)
    monkeypatch.setattr(
        "features.desktop.capability.service.is_desktop_shell_control", lambda *a: True
    )
    resets = []
    monkeypatch.setattr(models_route, "_invalidate_model_caches", lambda: resets.append(1))
    request = SimpleNamespace(headers={})

    def push():
        return models_route.import_endpoint(
            models_route.ImportRequest(**_topology()), request, None, model_db
        )

    push()
    assert resets == [1]
    push()  # e.g. only the shell's capability token rotated
    assert resets == [1]
