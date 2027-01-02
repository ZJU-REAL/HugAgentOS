from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json

import httpx
from sqlalchemy import delete, update

from core.foundation.db.models import ChatMessage, ChatSession, UserShadow
from core.foundation.harness.capability_errors import CloudUnavailable
from features.desktop.models import DesktopOutbox
from features.desktop.observability.projection import ingest, list_records
from features.desktop.observability.sync import DesktopSyncWorker, acknowledge, install_capture, prepare_batch
from tests.features.desktop.observability_support import bridge_identity, local_store, pytest, store  # noqa: F401


def _identity(subject: str, *, cloud_base: str = "http://cloud", center: str | None = None) -> dict:
    return {
        "cloud_base": cloud_base,
        "subject": subject,
        "device_id": "d",
        "shell_user_center_id": center or f"cloud:{subject}",
    }


@contextmanager
def _capturing(local_store, get_identity):
    remove = install_capture(local_store, get_identity)
    try:
        yield
    finally:
        remove()


def _seed_chat(factory, user_center_id, *rows):
    with factory() as db:
        db.add(UserShadow(user_id="local", username="U", user_center_id=user_center_id))
        db.add_all([ChatSession(chat_id="c", user_id="local", title="Before"), *rows])
        db.commit()


def _bridge(monkeypatch, state, identity):
    monkeypatch.setattr(bridge_identity, "get_state", state)
    monkeypatch.setattr(bridge_identity, "get_identity_state", lambda: identity)


def test_gateway_unknown_usage_keeps_desktop_usage_and_parent(store):
    def _ingest_one(db, kind, object_id, revision, payload, **kw):
        ingest(db, "u", "d", {"events": [{"kind": kind, "object_id": object_id, "revision": revision, "payload": payload}]}, **kw)

    with store() as db:
        _ingest_one(db, "usage", "local-attempt", 1, {"kind": "model", "call_id": "attempt", "prompt_tokens": 20, "completion_tokens": 5})
        _ingest_one(db, "model", "attempt", 2, {"usage_known": False, "status": "success"}, observation="gateway")
        rows, total = list_records(db, kind="model")
        assert total == 1 and rows[0]["payload"]["usage"]["prompt_tokens"] == 20
        _ingest_one(db, "tool", "t", 1, {"subagent_log_id": "parent", "status": "success"})
        _ingest_one(db, "tool", "t", 2, {"status": "success", "duration_ms": 10}, observation="gateway")
        assert list_records(db, kind="tool")[0][0]["payload"]["subagent_log_id"] == "parent"


def test_bulk_updates_are_uploaded_and_rollback_is_not(local_store):
    identity = _identity("u", cloud_base="https://cloud", center="cloud:center")
    with _capturing(local_store, lambda: identity):
        message = ChatMessage(message_id="m", chat_id="c", chat_seq=1, role="assistant", content="partial")
        _seed_chat(local_store, "cloud:center", message)
        with local_store() as db:
            first = prepare_batch(db, identity)
            assert {e["kind"] for e in first["events"]} == {"session", "message"}
            assert prepare_batch(db, {**identity, "subject": "bob"})["events"] == []
        with local_store() as db:
            db.execute(update(ChatMessage).where(ChatMessage.message_id == "m").values(content="final"))
            db.commit()
        with local_store() as db:
            # A late receipt for the old revision must not acknowledge the newer content.
            acknowledge(db, identity, {"acknowledged": first["events"]})
            batch = prepare_batch(db, identity)
            assert len(batch["events"]) == 1 and batch["events"][0]["payload"]["content"] == "final"
            acknowledge(db, identity, {"acknowledged": batch["events"]})
        with local_store() as db:
            db.get(ChatMessage, "m").content = "rolled back"
            db.flush()
            db.rollback()
        with local_store() as db:
            assert prepare_batch(db, identity)["events"] == []


def test_account_switch_during_upload_does_not_ack_old_account(local_store, monkeypatch):
    identity = _identity("alice")
    state = {"cloud_base": "http://cloud", "token": "alice-credential", "device_id": "d"}
    current = [state]
    _bridge(monkeypatch, lambda: current[0], identity)
    with _capturing(local_store, lambda: identity):
        _seed_chat(local_store, "cloud:alice")

        async def switch(request):
            body = json.loads(request.content)
            assert request.headers["authorization"] == "Bearer alice-credential"
            current[0] = {**state, "token": "bob-credential"}
            return httpx.Response(200, json={"data": {"acknowledged": body["events"]}})

        with pytest.raises(CloudUnavailable):
            asyncio.run(DesktopSyncWorker(local_store, transport=httpx.MockTransport(switch)).sync_once())
        with local_store() as db:
            assert len(prepare_batch(db, identity)["events"]) == 1


def test_blocked_upload_does_not_block_task_progress(local_store, monkeypatch):
    identity = _identity("u")
    state = {"cloud_base": "http://cloud", "token": "test", "device_id": "d"}
    _bridge(monkeypatch, lambda: state, identity)
    with _capturing(local_store, lambda: identity):
        _seed_chat(local_store, "cloud:u")

        async def scenario():
            entered, release = asyncio.Event(), asyncio.Event()

            async def slow_cloud(request):
                entered.set()
                await release.wait()
                return httpx.Response(200, json={"data": {"acknowledged": []}})

            worker = DesktopSyncWorker(local_store, transport=httpx.MockTransport(slow_cloud))
            upload = asyncio.create_task(worker.sync_once())
            await asyncio.wait_for(entered.wait(), timeout=2)

            def advance():
                with local_store() as db:
                    db.get(ChatSession, "c").title = "Task continued"
                    db.commit()

            await asyncio.wait_for(asyncio.to_thread(advance), timeout=1)
            assert not upload.done()
            release.set()
            await upload

        asyncio.run(scenario())


@pytest.mark.parametrize("finish", ["commit", "rollback"])
@pytest.mark.parametrize("operation", ["flush", "update", "delete"])
def test_capture_identity_is_stable_within_transaction_and_refreshes_on_reuse(local_store, finish, operation):
    alice = _identity("alice", cloud_base="https://cloud", center="center-alice")
    bob = _identity("bob", cloud_base="https://cloud", center="center-bob")
    with local_store() as db:
        for name in ("alice", "bob"):
            db.add(UserShadow(user_id=name, username=name, user_center_id="center-" + name))
        db.add(ChatSession(chat_id="existing", user_id="alice", title="before"))
        db.commit()
    identity = alice
    with _capturing(local_store, lambda: identity):
        with local_store() as db:
            db.begin()
            identity = bob  # Source transaction still belongs to its original account.
            if operation == "flush":
                db.add(ChatSession(chat_id="new-alice", user_id="alice", title="Alice"))
                db.flush()
            else:
                stmt = update(ChatSession).values(title="after") if operation == "update" else delete(ChatSession)
                db.execute(stmt.where(ChatSession.chat_id == "existing"))
            getattr(db, finish)()
            # Reuse the same Session. Neither commit nor rollback may retain Alice.
            with db.begin_nested():
                db.add(ChatSession(chat_id="new-bob", user_id="bob", title="Bob"))
                db.flush()
            db.commit()
        with local_store() as db:
            rows = db.query(DesktopOutbox).all()
            assert [(r.subject, r.object_id) for r in rows if r.subject == "bob"] == [("bob", "new-bob")]
            assert len([r for r in rows if r.subject == "alice"]) == (1 if finish == "commit" else 0)
