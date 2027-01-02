"""Local durable change capture and independently scheduled, bounded cloud delivery."""

from __future__ import annotations
from features.desktop.bridge import identity as bridge_identity

import asyncio
import json
import logging
import random
import time
from datetime import datetime

import httpx

from core.foundation.db.revisions.revision_commit import _statement_columns
from core.foundation.db.models import (
    ChatMessage, ChatRun, ChatSession, HarnessUsageAttempt, SkillCallLog, SubAgentCallLog, ToolCallLog, UserShadow,
)
from features.desktop.models import DesktopOutbox, utc_now_iso
from features.desktop.observability.projection import insert_for, key, public_payload
from features.desktop.constants import FIELDS
from sqlalchemy import case, event, func, inspect, or_, select, update
from sqlalchemy.exc import SQLAlchemyError

logger = logging.getLogger(__name__)
SOURCES = {
    "session": (ChatSession, "chat_id"),
    "message": (ChatMessage, "message_id"),
    "run": (ChatRun, "run_id"),
    "tool": (ToolCallLog, "id"),
    "skill": (SkillCallLog, "id"),
    "agent": (SubAgentCallLog, "id"),
    "usage": (HarnessUsageAttempt, "attempt_id"),
}
# What a run's upload is made of. ``updated_at`` is left out: every lease renewal moves it.
_RUN_FIELDS = {"message_id", "status", "started_at", "completed_at", "error_message", "usage", "request_payload"}
_BATCH_EVENTS = 32
# The cloud refuses the content itself; sending the same batch again cannot succeed.
_REJECTED_STATUSES = {400, 413, 422}
capture_errors = 0
# An idle worker sleeps this long unless a committed capture wakes it.
IDLE_INTERVAL = 45.0
# An unchanged empty status is re-sent at most this often, so the cloud device
# list (last_seen) stays meaningful without an upload every tick.
HEARTBEAT_SECONDS = 15 * 60
# Full history reconciliation is persisted per account; it reruns only after
# this long, or after a capture failure in this process.
RECONCILE_SECONDS = 24 * 60 * 60
RECONCILE_AFTER_ERROR_SECONDS = 10 * 60
BACKFILL_MARKER = ("backfill", "complete")
_wakers = set()

def notify_pending():
    """Wake delivery workers after a capture commit; safe from any thread."""
    for wake in list(_wakers):
        wake()

def scope(identity):
    return (
        DesktopOutbox.cloud_base == identity["cloud_base"],
        DesktopOutbox.subject == identity["subject"],
        DesktopOutbox.device_id == identity["device_id"],
    )

def local_owner(db, identity):
    return db.scalar(select(UserShadow.user_id).where(UserShadow.user_center_id == identity["shell_user_center_id"]))

def owner_of(db, row):
    owner = getattr(row, "user_id", None)
    if owner:
        return owner
    chat_id = getattr(row, "chat_id", None)
    if chat_id:
        return db.scalar(select(ChatSession.user_id).where(ChatSession.chat_id == chat_id))
    run_id = getattr(row, "run_id", None)
    if run_id:
        return db.scalar(select(ChatRun.user_id).where(ChatRun.run_id == run_id))
    return None

def owned_by(model, user_id):
    if hasattr(model, "user_id"):
        return model.user_id == user_id
    if hasattr(model, "chat_id"):
        return model.chat_id.in_(select(ChatSession.chat_id).where(ChatSession.user_id == user_id))
    return model.run_id.in_(select(ChatRun.run_id).where(ChatRun.user_id == user_id))

def outbox_id(identity, *parts):
    return key(identity["cloud_base"], identity["subject"], identity["device_id"], *parts)

def next_revision():
    """Microseconds, like the gateway's records.

    A counter would restart at 1 when the queue starts over (the cloud address changed), and the
    cloud ignores anything not newer than what it holds.
    """
    return time.time_ns() // 1000

def enqueue(db, identity, local_user_id, kind, oid, *, deleted=False, initial=False):
    values = dict(
        id=outbox_id(identity, kind, oid),
        cloud_base=identity["cloud_base"],
        subject=identity["subject"],
        device_id=identity["device_id"],
        local_user_id=local_user_id,
        kind=kind,
        object_id=oid,
        revision=next_revision(),
        pending=True,
        deleted=deleted,
        digest="",
        updated_at=utc_now_iso(),
    )
    stmt = insert_for(db, DesktopOutbox).values(**values)
    if initial:
        stmt = stmt.on_conflict_do_nothing(index_elements=["id"])
    else:
        stmt = stmt.on_conflict_do_update(
            index_elements=["id"],
            set_={
                "revision": case(
                    (DesktopOutbox.revision < values["revision"], values["revision"]),
                    else_=DesktopOutbox.revision + 1,
                ),
                "pending": True,
                "deleted": deleted,
                "updated_at": utc_now_iso(),
            },
        )
    db.execute(stmt)

def _uploads_change(row):
    """Whether a flushed run changed anything the cloud keeps; leases and counters do not count."""
    attributes = inspect(row).attrs
    return any(attributes[name].history.has_changes() for name in _RUN_FIELDS)

def install_capture(factory, identity_provider):
    """One short reference write in the source transaction; no payload serialization or networking."""
    identity_key = "desktop_observability_identity"
    captured_key = "desktop_observability_captured"

    def snapshot_identity(db, transaction):
        if transaction.parent is None:
            # Session transactions begin before connection checkout or SQL.
            # Never acquire the account lock after a database write: capability
            # publication deliberately holds that lock while committing its index.
            identity = identity_provider()
            db.info[identity_key] = dict(identity) if identity else None

    def forget_identity(db, transaction):
        if transaction.parent is None:
            db.info.pop(identity_key, None)
            db.info.pop(captured_key, None)

    def wake_after_commit(db):
        # Wake only once the rows are visible to the worker's own session.
        if db.info.pop(captured_key, False):
            notify_pending()

    def transaction_identity(db):
        if not db.in_transaction():
            db.begin()
        return db.info.get(identity_key)

    def capture(db, _context):
        global capture_errors
        changes = [
            (kind, row, pk)
            for row in (list(db.new) + list(db.dirty) + list(db.deleted))
            for kind, (model, pk) in SOURCES.items()
            if isinstance(row, model)
            and (kind != "run" or row in db.new or row in db.deleted or _uploads_change(row))
        ]
        if not changes:
            return
        identity = db.info.get(identity_key)
        if not identity or not identity.get("device_id") or not identity.get("subject"):
            return
        try:
            # Isolate a failed capture write so observability never aborts the source transaction.
            with db.connection().begin_nested():
                local_id = local_owner(db, identity)
                if not local_id:
                    return
                for kind, row, pk in changes:
                    if owner_of(db, row) == local_id:
                        enqueue(db, identity, local_id, kind, str(getattr(row, pk)), deleted=row in db.deleted,)
                        db.info[captured_key] = True
        except Exception:
            capture_errors += 1
            logger.warning("desktop observation capture failed; pending reconciliation required")

    def capture_statement(state):
        global capture_errors
        mapper = state.bind_mapper
        selected = next(
            (
                (kind, model, pk)
                for kind, (model, pk) in SOURCES.items()
                if mapper is not None and mapper.class_ is model
            ),
            None,
        )
        if not selected or not (state.is_update or state.is_delete):
            return state.invoke_statement()
        identity = transaction_identity(state.session)
        if not identity or not identity.get("device_id"):
            return state.invoke_statement()
        kind, model, pk = selected
        if kind == "run" and state.is_update:
            columns = _statement_columns(state.statement)
            if columns is not None and not columns & _RUN_FIELDS:
                return state.invoke_statement()
        db = state.session
        selected_ids = []
        try:
            local_id = local_owner(db, identity)
            if local_id:
                query = select(getattr(model, pk)).where(owned_by(model, local_id))
                if state.statement.whereclause is not None:
                    query = query.where(state.statement.whereclause)
                selected_ids = [str(oid) for oid in db.scalars(query.limit(257)).all()]
                if len(selected_ids) > 256:
                    capture_errors += 1
                    selected_ids = selected_ids[:256]
        except Exception:
            capture_errors += 1
        result = state.invoke_statement()
        if selected_ids and getattr(result, "rowcount", 0):
            try:
                with db.connection().begin_nested():
                    for oid in selected_ids:
                        enqueue(db, identity, local_id, kind, oid, deleted=state.is_delete)
                db.info[captured_key] = True
            except Exception:
                capture_errors += 1
                logger.warning("desktop bulk observation capture failed")
        return result
    event.listen(factory, "after_transaction_create", snapshot_identity)
    event.listen(factory, "after_transaction_end", forget_identity)
    event.listen(factory, "after_flush", capture)
    event.listen(factory, "after_commit", wake_after_commit)
    event.listen(factory, "do_orm_execute", capture_statement, retval=True)

    def remove():
        event.remove(factory, "after_transaction_create", snapshot_identity)
        event.remove(factory, "after_transaction_end", forget_identity)
        event.remove(factory, "after_flush", capture)
        event.remove(factory, "after_commit", wake_after_commit)
        event.remove(factory, "do_orm_execute", capture_statement)
    return remove

def payload_for(db, item):
    model, _ = SOURCES[item.kind]
    row = db.get(model, item.object_id)
    if row is None or item.deleted:
        return {"deleted": True}
    if owner_of(db, row) != item.local_user_id:
        return {"deleted": True}
    payload = {k: getattr(row, k, None) for k in FIELDS[item.kind].split()}
    payload["execution_location"] = "local"
    if item.kind == "run":
        payload["agent_id"] = (row.request_payload or {}).get("agent_id") or "main_agent"
    elif getattr(row, "message_id", None):
        payload["run_id"] = (
            db.scalar(
                select(ChatRun.run_id)
                .where(
                    ChatRun.user_id == item.local_user_id,
                    or_(
                        ChatRun.message_id == row.message_id,
                        ChatRun.user_message_id == row.message_id,
                    ),
                )
                .limit(1)
            )
            or ""
        )
    if item.kind == "usage":
        payload["call_id"] = (row.attempt_metadata or {}).get("gateway_call_id", "")
        run = db.get(ChatRun, row.run_id)
        if run is not None:
            payload["chat_id"] = run.chat_id
    if item.kind in {"skill", "agent"}:
        source = str(getattr(row, "skill_source", "") or "")
        payload["capability_origin"] = "cloud" if "cloud" in source else "unknown"
    return public_payload(item.kind, payload)

def set_aside(db, item, reason):
    """Stop offering a record that cannot be delivered, so that it does not block the ones behind it.

    The daily reconciliation, or the next change of the record, offers it again.
    """
    logger.warning("desktop record not uploaded kind=%s object_id=%s reason=%s", item.kind, item.object_id, reason)
    db.execute(
        update(DesktopOutbox)
        .where(DesktopOutbox.id == item.id, DesktopOutbox.revision == item.revision)
        .values(pending=False, digest="")
    )
    db.commit()

def prepare_batch(db, identity, limit=_BATCH_EVENTS):
    q = select(DesktopOutbox).where(*scope(identity), DesktopOutbox.pending.is_(True))
    pending = db.scalar(select(func.count()).select_from(q.subquery()))
    items = db.scalars(q.order_by(DesktopOutbox.updated_at, DesktopOutbox.id).limit(limit)).all()
    events, size = [], 0
    for item in items:
        try:
            payload = payload_for(db, item)
            e = dict(kind=item.kind, object_id=item.object_id, revision=item.revision, payload=payload)
            n = len(json.dumps(e, ensure_ascii=False).encode())
        except SQLAlchemyError:
            raise
        except Exception as exc:
            set_aside(db, item, type(exc).__name__)
            pending -= 1
            continue
        if events and size + n > 1024 * 1024:
            break
        events.append(e)
        size += n
    return {"events": events, "pending": max(0, pending - len(events)), "capture_errors": capture_errors}

def acknowledge(db, identity, response):
    for ack in response.get("acknowledged", []):
        db.execute(
            update(DesktopOutbox)
            .where(
                *scope(identity),
                DesktopOutbox.kind == ack["kind"],
                DesktopOutbox.object_id == ack["object_id"],
                DesktopOutbox.revision == ack["revision"],
            )
            .values(pending=False, digest=key(json.dumps(ack.get("payload", {}), sort_keys=True)))
        )
    db.commit()

def _digest(db, item):
    try:
        return key(json.dumps(payload_for(db, item), sort_keys=True))
    except SQLAlchemyError:
        raise
    except Exception:
        return ""  # Still cannot be serialized: stays set aside.

def backfill_step(db, identity, cursors):
    """Bounded historical reconciliation, outside task execution; resume on the next worker tick."""
    local_id = local_owner(db, identity)
    if not local_id:
        return False
    for kind, (model, pk) in SOURCES.items():
        if cursors.get(kind) is None and kind in cursors:
            continue
        column = getattr(model, pk)
        q = select(model).where(column > cursors.get(kind, ""), owned_by(model, local_id)).order_by(column).limit(64)
        rows = db.scalars(q).all()
        for row in rows:
            oid = str(getattr(row, pk))
            current = db.get(DesktopOutbox, outbox_id(identity, kind, oid))
            if current is None:
                enqueue(db, identity, local_id, kind, oid, initial=True)
            elif not current.pending and _digest(db, current) != current.digest:
                enqueue(db, identity, local_id, kind, oid)
        cursors[kind] = str(getattr(rows[-1], pk)) if len(rows) == 64 else None
        db.commit()
        return True
    return False

def backfill_done(cursors):
    return len(cursors) == len(SOURCES) and all(v is None for v in cursors.values())

def backfill_completed_at(db, identity):
    """Wall-clock completion of the last full reconciliation for this account, or None."""
    row = db.get(DesktopOutbox, outbox_id(identity, *BACKFILL_MARKER))
    if row is None:
        return None
    try:
        return datetime.fromisoformat(row.updated_at).timestamp()
    except (TypeError, ValueError):
        return None

def mark_backfill_complete(db, identity):
    now = utc_now_iso()
    values = dict(
        id=outbox_id(identity, *BACKFILL_MARKER),
        cloud_base=identity["cloud_base"],
        subject=identity["subject"],
        device_id=identity["device_id"],
        local_user_id=local_owner(db, identity) or "",
        kind=BACKFILL_MARKER[0],
        object_id=BACKFILL_MARKER[1],
        revision=1,
        pending=False,
        deleted=False,
        digest="",
        updated_at=now,
    )
    db.execute(
        insert_for(db, DesktopOutbox)
        .values(**values)
        .on_conflict_do_update(index_elements=["id"], set_={"updated_at": now, "pending": False})
    )
    db.commit()

class DesktopSyncWorker:
    def __init__(self, factory, *, interval=3.0, idle_interval=IDLE_INTERVAL, transport=None):
        self.factory, self.interval, self.transport = factory, interval, transport
        self.idle_interval = idle_interval
        self.task = None
        self.cursors = {}
        self.account = None
        # Wall-clock time of the last completed reconciliation (persisted per account).
        self.reconciled_at = None
        self.errors_at_reconcile = capture_errors
        self.delivered = None
        self.delivered_at = 0.0
        self.client = None
        self.client_key = None
        self.wake = None
        # Halved while the cloud refuses a batch, down to the record it refuses.
        self.batch_limit = _BATCH_EVENTS

    async def switch_account(self, account, identity):
        """Isolate per-account state; a persisted completed scan is not repeated."""
        self.account, self.cursors, self.delivered = account, {}, None
        self.errors_at_reconcile = capture_errors
        await self.close_client()
        def load():
            with self.factory() as db:
                return backfill_completed_at(db, identity)
        self.reconciled_at = await asyncio.to_thread(load)
        if self.reconciled_at is not None:
            self.cursors = dict.fromkeys(SOURCES)

    def reconcile_due(self):
        if not backfill_done(self.cursors):
            return False
        if self.reconciled_at is None or time.time() - self.reconciled_at > RECONCILE_SECONDS:
            return True
        # A failed capture may have dropped a change; rescan, but not on every failure.
        return (
            capture_errors > self.errors_at_reconcile
            and time.time() - self.reconciled_at > RECONCILE_AFTER_ERROR_SECONDS
        )

    async def http_client(self):
        from features.desktop.observability.delivery import new_client
        client_key = (self.account, asyncio.get_running_loop())
        if self.client is not None and self.client_key != client_key:
            await self.close_client()
        if self.client is None:
            self.client, self.client_key = new_client(self.transport), client_key
        return self.client

    async def close_client(self):
        client, loop = self.client, (self.client_key or (None, None))[1]
        self.client, self.client_key = None, None
        # A client bound to another (closed) event loop cannot be closed from here.
        if client is not None and loop is asyncio.get_running_loop():
            try:
                await client.aclose()
            except Exception:
                pass

    async def sync_once(self):
        """One delivery tick. Returns True while more work is immediately available."""
        from features.desktop.observability.delivery import deliver_batch
        state, identity = bridge_identity.get_state(), bridge_identity.get_identity_state()
        if not state or not identity or not identity.get("device_id"):
            return False
        account = outbox_id(identity)
        if account != self.account:
            await self.switch_account(account, identity)
        if self.reconcile_due():
            self.cursors = {}
            self.errors_at_reconcile = capture_errors
        def prepare():
            with self.factory() as db:
                progressed = False
                if not backfill_done(self.cursors):
                    progressed = backfill_step(db, identity, self.cursors)
                    if backfill_done(self.cursors):
                        mark_backfill_complete(db, identity)
                        self.reconciled_at = time.time()
                batch = prepare_batch(db, identity, self.batch_limit)
                batch["reconciling"] = not backfill_done(self.cursors)
                return batch, progressed
        batch, progressed = await asyncio.to_thread(prepare)
        status = (account, batch["pending"], batch["capture_errors"], batch["reconciling"])
        more = bool(batch["pending"]) or (batch["reconciling"] and progressed)
        if (
            not batch["events"]
            and status == self.delivered
            and time.monotonic() - self.delivered_at < HEARTBEAT_SECONDS
        ):
            # Nothing new to report: no upload.
            return more
        client = await self.http_client()
        try:
            body = await deliver_batch(state, batch, client=client)
        except httpx.HTTPStatusError as exc:
            status_code, events = exc.response.status_code, batch["events"]
            # A single record is far below the cloud's size limit: a 413 for it comes from a proxy
            # and passes, so the record stays queued.
            if status_code not in _REJECTED_STATUSES or not events or (status_code == 413 and len(events) == 1):
                raise
            await asyncio.to_thread(self.narrow, identity, events, status_code)
            return True
        self.batch_limit = min(_BATCH_EVENTS, self.batch_limit * 2)
        bridge_identity.require_current_account(state)
        self.delivered, self.delivered_at = status, time.monotonic()
        result = body.get("data", {})
        # Accept acknowledgements only for this exact sent batch.
        allowed = {(e["kind"], e["object_id"], e["revision"]) for e in batch["events"]}
        accepted = {
            (a.get("kind"), a.get("object_id"), a.get("revision"))
            for a in result.get("acknowledged", [])
            if isinstance(a, dict)
        }
        acks = [e for e in batch["events"] if (e["kind"], e["object_id"], e["revision"]) in accepted & allowed]
        def finish():
            with self.factory() as db:
                acknowledge(db, identity, {"acknowledged": acks})
        await asyncio.to_thread(finish)
        return more or bool(batch["events"])

    def narrow(self, identity, events, status):
        if len(events) > 1:
            self.batch_limit = len(events) // 2
            return
        with self.factory() as db:
            event_ = events[0]
            item = db.get(DesktopOutbox, outbox_id(identity, event_["kind"], event_["object_id"]))
            if item is not None and item.revision == event_["revision"]:
                set_aside(db, item, status)
        self.batch_limit = _BATCH_EVENTS

    async def pause(self, delay, *, wakeable):
        if not wakeable:
            await asyncio.sleep(delay)
            return
        try:
            await asyncio.wait_for(self.wake.wait(), delay)
        except asyncio.TimeoutError:
            pass

    async def run(self):
        loop = asyncio.get_running_loop()
        self.wake = asyncio.Event()
        def waker():
            try:
                loop.call_soon_threadsafe(self.wake.set)
            except RuntimeError:
                pass  # The loop is closing.
        _wakers.add(waker)
        failures, busy, last = 0, True, None
        try:
            while True:
                if failures:
                    # Backoff is never cut short by new captures.
                    await self.pause(
                        min(60, self.interval * 2 ** min(failures, 5)) + random.random() * 0.3,
                        wakeable=False,
                    )
                elif busy:
                    await self.pause(self.interval + random.random() * 0.3, wakeable=False)
                else:
                    await self.pause(self.idle_interval + random.random() * 0.3, wakeable=True)
                    # Bursts of commits still deliver at most once per busy interval.
                    if last is not None:
                        wait = self.interval - (time.monotonic() - last)
                        if wait > 0:
                            await asyncio.sleep(wait)
                self.wake.clear()
                last = time.monotonic()
                try:
                    busy = await self.sync_once()
                    failures = 0
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    failures += 1
                    logger.warning("desktop log delivery deferred error_type=%s", type(exc).__name__)
        finally:
            _wakers.discard(waker)

    def start(self):
        if self.task is None:
            self.task = asyncio.create_task(self.run())

    async def stop(self):
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            self.task = None
        await self.close_client()
