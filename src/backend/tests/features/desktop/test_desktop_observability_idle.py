"""An idle desktop sends nothing, wakes on new captures and reconciles history once."""

import asyncio
import base64
import json
import time

import httpx
import pytest
from sqlalchemy import create_engine, update
from sqlalchemy.orm import sessionmaker

from core.db.models import ChatSession, UserShadow
from features.desktop.bridge import client_state as bridge_client_state
from features.desktop.bridge import identity as bridge_identity
from features.desktop.models import DesktopOutbox
from features.desktop.observability import delivery as delivery_module
from features.desktop.observability import sync
from features.desktop.observability.sync import SOURCES, DesktopSyncWorker, install_capture


def token(user="alice"):
    payload = (
        base64.urlsafe_b64encode(
            json.dumps(dict(u=user, c=user, d="d", a=1, h="session", nonce="n")).encode()
        )
        .decode()
        .rstrip("=")
    )
    return f"dcap2.{payload}.signature"


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    engine = create_engine(
        "sqlite:///" + str(tmp_path / "local.db"), connect_args={"check_same_thread": False}
    )
    for model in {UserShadow, DesktopOutbox, *(m for m, _ in SOURCES.values())}:
        model.__table__.create(engine)
    factory = sessionmaker(bind=engine)
    state = dict(
        cloud_base="http://cloud", token=token(), device_id="d", expires_at=time.time() + 3600
    )
    identity = dict(
        cloud_base="http://cloud",
        subject="alice",
        device_id="d",
        shell_user_center_id="cloud:alice",
    )
    monkeypatch.setattr(bridge_client_state, "state", state)
    monkeypatch.setattr(bridge_client_state, "state_loaded", True)
    monkeypatch.setattr(bridge_client_state, "credential_rejected", "")
    monkeypatch.setattr(bridge_identity, "get_identity_state", lambda: identity)
    remove = install_capture(factory, lambda: identity)
    with factory() as db:
        db.add(UserShadow(user_id="local", username="Alice", user_center_id="cloud:alice"))
        db.add(ChatSession(chat_id="c0", user_id="local", title="history"))
        db.commit()
    batches = []

    async def cloud(request):
        batch = json.loads(request.content)
        batches.append(batch)
        acks = [
            {"kind": e["kind"], "object_id": e["object_id"], "revision": e["revision"]}
            for e in batch["events"]
        ]
        return httpx.Response(200, json={"data": {"acknowledged": acks}})

    yield factory, identity, batches, httpx.MockTransport(cloud)
    remove()
    engine.dispose()


def drain(worker, ticks=len(SOURCES) + 3):
    async def go():
        for _ in range(ticks):
            await worker.sync_once()

    asyncio.run(go())


def count_backfill(monkeypatch):
    calls = []
    real = sync.backfill_step

    def counted(db, identity, cursors):
        calls.append(dict(cursors))
        return real(db, identity, cursors)

    monkeypatch.setattr(sync, "backfill_step", counted)
    return calls


def test_idle_worker_sends_nothing_until_status_changes_or_heartbeat(desktop, monkeypatch):
    factory, _, batches, transport = desktop
    worker = DesktopSyncWorker(factory, transport=transport)
    drain(worker)
    assert batches[0]["events"] and batches[0]["reconciling"] is True
    # The final upload reports that reconciliation finished; nothing after it.
    assert batches[-1] == {"events": [], "pending": 0, "capture_errors": 0, "reconciling": False}
    sent = len(batches)
    drain(worker, ticks=20)
    assert len(batches) == sent

    # A rare heartbeat keeps the cloud device list's last_seen current.
    monkeypatch.setattr(sync, "HEARTBEAT_SECONDS", 0)
    drain(worker, ticks=1)
    assert len(batches) == sent + 1 and batches[-1]["events"] == []


def test_new_capture_wakes_idle_worker_promptly(desktop):
    factory, _, batches, transport = desktop
    worker = DesktopSyncWorker(factory, interval=0.05, idle_interval=30, transport=transport)

    async def scenario():
        worker.start()
        try:
            deadline = time.monotonic() + 5
            while not (batches and batches[-1]["reconciling"] is False):
                assert time.monotonic() < deadline, "initial reconciliation never finished"
                await asyncio.sleep(0.02)
            await asyncio.sleep(0.3)  # Now idle, waiting up to 30 s.
            sent = len(batches)

            def write():  # Source writes commit on worker threads in production.
                with factory() as db:
                    db.add(ChatSession(chat_id="c1", user_id="local", title="new"))
                    db.commit()

            started = time.monotonic()
            await asyncio.to_thread(write)
            while not any(e["object_id"] == "c1" for b in batches[sent:] for e in b["events"]):
                assert time.monotonic() - started < 2, "worker was not woken by the capture"
                await asyncio.sleep(0.02)
        finally:
            await worker.stop()

    asyncio.run(scenario())


def test_uncommitted_capture_does_not_wake(desktop):
    factory, _, _, _ = desktop
    woken = []
    sync._wakers.add(lambda: woken.append(1))
    try:
        with factory() as db:
            db.add(ChatSession(chat_id="c2", user_id="local", title="rolled back"))
            db.flush()
            db.rollback()
        assert woken == []
        with factory() as db:
            db.add(ChatSession(chat_id="c3", user_id="local", title="kept"))
            db.commit()
        assert woken == [1]
    finally:
        sync._wakers.clear()


def test_history_backfill_is_one_shot_across_restarts(desktop, monkeypatch):
    factory, identity, batches, transport = desktop
    calls = count_backfill(monkeypatch)
    drain(DesktopSyncWorker(factory, transport=transport))
    assert len(calls) == len(SOURCES)

    worker = DesktopSyncWorker(factory, transport=transport)
    calls.clear()
    drain(worker, ticks=20)  # Restart: the persisted marker skips the full scan.
    assert calls == []
    # The marker is never uploaded.
    assert all(e["kind"] in SOURCES for b in batches for e in b["events"])

    # New rows still arrive through capture without a rescan.
    with factory() as db:
        db.add(ChatSession(chat_id="c4", user_id="local", title="live"))
        db.commit()
    drain(worker, ticks=2)
    assert calls == [] and batches[-1]["events"][0]["object_id"] == "c4"

    # A day later, one low-frequency reconciliation runs again.
    with factory() as db:
        db.execute(
            update(DesktopOutbox)
            .where(DesktopOutbox.id == sync.marker_id(identity))
            .values(updated_at="2000-01-01T00:00:00+00:00")
        )
        db.commit()
    calls.clear()
    drain(DesktopSyncWorker(factory, transport=transport))
    assert len(calls) == len(SOURCES)


def test_backfill_marker_is_per_account(desktop, monkeypatch):
    factory, identity, _, transport = desktop
    drain(DesktopSyncWorker(factory, transport=transport))
    calls = count_backfill(monkeypatch)
    identity["device_id"] = "other-device"
    bridge_client_state.state["device_id"] = "other-device"
    drain(DesktopSyncWorker(factory, transport=transport))
    assert len(calls) == len(SOURCES)


def test_capture_failure_schedules_a_rescan(desktop, monkeypatch):
    factory, _, _, transport = desktop
    worker = DesktopSyncWorker(factory, transport=transport)
    drain(worker)
    calls = count_backfill(monkeypatch)
    monkeypatch.setattr(sync, "capture_errors", sync.capture_errors + 1)
    drain(worker)
    assert calls == []  # Debounced right after a completed scan.
    monkeypatch.setattr(sync, "RECONCILE_AFTER_ERROR_SECONDS", 0)
    drain(worker)
    assert len(calls) == len(SOURCES)


def test_one_http_client_per_account_and_closed_on_switch(desktop, monkeypatch):
    factory, identity, batches, transport = desktop
    created = []
    real = delivery_module.new_client

    def tracked(transport=None):
        client = real(transport)
        created.append(client)
        return client

    monkeypatch.setattr(delivery_module, "new_client", tracked)
    worker = DesktopSyncWorker(factory, transport=transport)

    async def go():
        for i in range(len(SOURCES) + 2):
            await worker.sync_once()
        with factory() as db:
            for i in range(3):
                db.add(ChatSession(chat_id=f"n{i}", user_id="local", title="x"))
                db.commit()
                await worker.sync_once()
        assert len(created) == 1 and len(batches) >= 4
        identity["subject"] = "bob"  # Account switch: the old connection is not reused.
        await worker.sync_once()
        assert created[0].is_closed and worker.client is not created[0]
        await worker.stop()
        assert worker.client is None and all(c.is_closed for c in created)

    asyncio.run(go())
