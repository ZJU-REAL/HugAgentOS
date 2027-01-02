"""An idle desktop sends nothing, wakes on new captures and reconciles history once."""

import asyncio
import json
import time

import httpx
import pytest
from sqlalchemy import create_engine, update

from core.foundation.db.models import ChatSession
from features.desktop.bridge import client_state as bridge_client_state
from features.desktop.models import DesktopOutbox
from features.desktop.observability import sync
from features.desktop.observability.sync import SOURCES, DesktopSyncWorker
from tests.features.desktop.observability_support import signed_in_desktop


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    engine = create_engine(
        "sqlite:///" + str(tmp_path / "local.db"), connect_args={"check_same_thread": False}
    )
    batches = []

    async def cloud(request):
        batch = json.loads(request.content)
        batches.append(batch)
        acks = [
            {"kind": e["kind"], "object_id": e["object_id"], "revision": e["revision"]}
            for e in batch["events"]
        ]
        return httpx.Response(200, json={"data": {"acknowledged": acks}})

    with signed_in_desktop(monkeypatch, engine, chat_id="c0", title="history") as (
        factory,
        identity,
        _,
    ):
        yield factory, identity, batches, httpx.MockTransport(cloud)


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
            .where(DesktopOutbox.id == sync.outbox_id(identity, *sync.BACKFILL_MARKER))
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
