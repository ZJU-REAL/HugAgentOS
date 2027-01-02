"""One broken record neither breaks the management queries nor stops the ones behind it."""

import asyncio
import json
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import create_engine, select, update

from core.foundation.db.models import ChatRun, ChatSession, ToolCallLog
from core.foundation.infra.time import utc_now
from features.desktop.models import DesktopOutbox, DesktopRecord, DesktopSyncDevice
from features.desktop.observability import sync
from features.desktop.observability.projection import ingest, public_payload, remove_user_records
from features.desktop.observability.sync import SOURCES, DesktopSyncWorker
from tests.features.desktop.observability_support import signed_in_desktop, store  # noqa: F401


def _event(kind, oid, payload, revision=1):
    return {"kind": kind, "object_id": oid, "revision": revision, "payload": payload}


def test_uploaded_text_loses_nul_and_half_surrogates(store):  # noqa: F811
    payload = {"tool_name": "Bash", "tool_result": {"out\x00": ["a\x00b", "\ud83d!", "好😀"]}}
    with store() as db:
        ingest(db, "u", "d", {"events": [_event("tool", "t", payload)]})
        saved = db.scalar(select(DesktopRecord)).payload
    assert saved["tool_result"] == {"out": ["ab", "?!", "好😀"]}


def test_fields_cast_by_management_queries_are_whole_numbers(store):  # noqa: F811
    tool = {"duration_ms": "abc", "exit_code": 2**40, "chat_seq": True}
    model = {"usage": {"prompt_tokens": 1.5, "completion_tokens": "7", "note": "x"}, "usage_known": "yes"}
    with store() as db:
        ingest(db, "u", "d", {"events": [
            _event("tool", "t", tool),
            _event("model", "m", model),
            _event("agent", "a", {"token_usage": "abc", "duration_ms": 12}),
        ]})
        saved = {row.object_id: row.payload for row in db.scalars(select(DesktopRecord))}
    assert saved["t"]["duration_ms"] is None
    assert saved["m"]["usage"] == {"prompt_tokens": 1, "completion_tokens": 7, "note": "x"}
    assert saved["m"]["usage_known"] is None
    assert saved["a"] == {"token_usage": None, "duration_ms": 12}


def test_object_id_that_cannot_be_stored_is_refused(store):  # noqa: F811
    with store() as db, pytest.raises(ValueError):
        ingest(db, "u", "d", {"events": [_event("tool", "a\x00", {})]})


def test_deleted_user_leaves_only_billing_figures(store):  # noqa: F811
    model = {"chat_id": "c", "model": "m1", "usage": {"prompt_tokens": 3}, "usage_known": True, "error": "secret text"}
    with store() as db:
        for user in ("gone", "kept"):
            ingest(db, user, "d", {"events": [
                _event("message", "x", {"chat_id": "c", "content": "private"}), _event("model", "y", model),
            ]})
        remove_user_records(db, "gone")
        db.commit()
        rows = db.scalars(select(DesktopRecord).where(DesktopRecord.user_id == "gone")).all()
        assert [(r.kind, r.chat_id, r.payload) for r in rows] == [
            ("model", "", {"model": "m1", "usage": {"prompt_tokens": 3}, "usage_known": True, "status": "failed"})
        ]
        assert len(db.scalars(select(DesktopRecord).where(DesktopRecord.user_id == "kept")).all()) == 2
        assert [d.user_id for d in db.scalars(select(DesktopSyncDevice))] == ["kept"]


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "l.db"), connect_args={"check_same_thread": False})
    sent, refused = [], set()

    async def cloud(request):
        events = json.loads(request.content)["events"]
        if refused & {e["object_id"] for e in events}:
            return httpx.Response(400, json={})
        sent.extend(e["object_id"] for e in events)
        return httpx.Response(200, json={"data": {"acknowledged": [
            {k: e[k] for k in ("kind", "object_id", "revision")} for e in events]}})

    with signed_in_desktop(monkeypatch, engine, chat_id="c0", title="history") as (factory, identity, _):
        yield factory, identity, sent, refused, httpx.MockTransport(cloud)


def _sync(worker, ticks=60):
    async def go():
        for _ in range(ticks):
            await worker.sync_once()

    asyncio.run(go())


def _add_chats(factory, count):
    with factory() as db:
        db.add_all(ChatSession(chat_id=f"n{i:02}", user_id="local", title="t") for i in range(count))
        db.commit()


def test_record_the_cloud_refuses_does_not_block_the_queue(desktop):
    factory, _, sent, refused, transport = desktop
    worker = DesktopSyncWorker(factory, transport=transport)
    _sync(worker, len(SOURCES) + 3)
    refused.add("n07")
    _add_chats(factory, 40)
    _sync(worker)
    assert {f"n{i:02}" for i in range(40)} - set(sent) == {"n07"}
    with factory() as db:
        assert not db.scalars(select(DesktopOutbox).where(DesktopOutbox.pending.is_(True))).all()


def test_record_that_cannot_be_serialized_does_not_block_the_queue(desktop, monkeypatch):
    factory, identity, sent, _, transport = desktop
    real = sync.payload_for

    def payload_for(db, item):
        if item.object_id == "n01":
            raise ValueError("broken")
        return real(db, item)

    monkeypatch.setattr(sync, "payload_for", payload_for)
    _add_chats(factory, 3)
    _sync(DesktopSyncWorker(factory, transport=transport), 20)
    assert {"n00", "n02"} <= set(sent) and "n01" not in sent


def test_a_half_surrogate_in_a_tool_result_is_uploaded(desktop):
    factory, _, sent, _, transport = desktop
    with factory() as db:
        db.add(ToolCallLog(id="t1", chat_id="c0", user_id="local", tool_name="Bash", status="success",
                           tool_result={"out": "\ud83d"}))
        db.commit()
    _sync(DesktopSyncWorker(factory, transport=transport), 12)
    assert "t1" in sent


def _run_state(factory):
    with factory() as db:
        row = db.scalar(select(DesktopOutbox).where(DesktopOutbox.kind == "run"))
        return row.revision


def test_lease_renewals_and_counters_do_not_queue_a_run(desktop):
    factory = desktop[0]
    now = utc_now()
    with factory() as db:
        db.add(ChatRun(run_id="r", task_no="RW-1", chat_id="c0", user_id="local", message_id="m", status="running"))
        db.commit()
    before = _run_state(factory)
    with factory() as db:
        db.query(ChatRun).filter(ChatRun.run_id == "r").update(
            {ChatRun.lease_expires_at: now + timedelta(minutes=1), ChatRun.updated_at: now}, synchronize_session=False)
        row = db.get(ChatRun, "r")
        row.operation_seq, row.last_event_offset, row.updated_at = 5, 64, now
        db.commit()
    assert _run_state(factory) == before
    with factory() as db:
        db.query(ChatRun).filter(ChatRun.run_id == "r").update({ChatRun.status: "completed"}, synchronize_session=False)
        db.commit()
    changed = _run_state(factory)
    assert changed > before
    with factory() as db:
        db.get(ChatRun, "r").usage = {"prompt_tokens": 1}
        db.commit()
    assert _run_state(factory) > changed


def test_a_queue_that_starts_over_is_newer_than_what_the_cloud_holds(desktop):
    factory, identity, *_ = desktop
    with factory() as db:
        first = db.scalar(select(DesktopOutbox.revision).where(DesktopOutbox.object_id == "c0"))
        for _ in range(3):
            sync.enqueue(db, identity, "local", "session", "c0")
        last = db.scalar(select(DesktopOutbox.revision).where(DesktopOutbox.object_id == "c0"))
        sync.enqueue(db, {**identity, "cloud_base": "https://cloud"}, "local", "session", "c0")
        moved = db.scalar(select(DesktopOutbox.revision).where(DesktopOutbox.cloud_base == "https://cloud"))
        # A clock that went back still moves the revision forward.
        db.execute(update(DesktopOutbox).values(revision=2**60))
        sync.enqueue(db, identity, "local", "session", "c0")
        assert 2**60 + 1 in db.scalars(select(DesktopOutbox.revision)).all()
    assert first < last < moved


def test_ordinary_payload_is_unchanged():
    payload = {"id": 1, "tool_name": "Bash", "duration_ms": 12, "tool_args": {"command": "ls"}, "status": "success"}
    assert public_payload("tool", payload) == payload
