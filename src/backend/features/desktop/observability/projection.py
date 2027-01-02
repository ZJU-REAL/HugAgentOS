"""Cloud management projection. Delivery is idempotent and isolated by authenticated identity."""

from __future__ import annotations

import hashlib
import json
import math
import re

from core.foundation.db.models import UserShadow
from features.desktop.models import DesktopRecord, DesktopSyncDevice, utc_now_iso
from features.desktop.observability.fields import counterpart_identity, desktop_counterpart, gateway_counterpart
from sqlalchemy import delete, func, or_, select, update
from core.foundation.db.paging import apply_page
from features.desktop.constants import FIELDS, MAX_BATCH_BYTES

KINDS = {"session", "message", "run", "tool", "skill", "agent", "usage", "model"}
MAX_EVENT_BYTES = 512 * 1024
SECRET_KEY = re.compile(r"password|passwd|token|api.?key|authorization|cookie|secret|credential|access.?key", re.I)
SECRET_TEXT = re.compile(
    r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+|\b(?:sk-[A-Za-z0-9_-]{8,}|dcap[12]\.[A-Za-z0-9._-]+)"
)
ASSIGNMENT = re.compile(
    r"""(?i)((?:password|api[_-]?key|access[_-]?key|secret|token|authorization)\s*[:=]\s*["']?)[^\s,"'}]+"""
)
_TOKEN_COUNTS = {"prompt_tokens", "completion_tokens", "total_tokens", "cache_read_tokens", "cache_write_tokens"}
_NUMBER_FIELDS = _TOKEN_COUNTS | {
    "duration_ms", "latency_ms", "exit_code", "chat_seq", "message_count", "attempt_seq",
    "tool_calls_count", "skill_calls_count",
}
# What usage reports read of a model call.
_BILLED_FIELDS = {"provider", "model", "status", "usage", "usage_known", "created_at"}
EXTRA_FIELDS = {"run_id", "deleted", "truncated", "execution_location", "capability_origin", "call_id", "usage_known"}

def key(*parts):
    return hashlib.sha256("\0".join(str(p) for p in parts).encode()).hexdigest()

def clean_text(value):
    """Text PostgreSQL can store and read back.

    SQLite keeps a NUL and half a surrogate pair; the ``json`` column accepts both escaped, but
    then every query that reads any field of that row fails.
    """
    if "\x00" in value:
        value = value.replace("\x00", "")
    return value if value.isascii() else value.encode("utf-8", "replace").decode()

def _whole_number(value):
    """An integer the management queries can cast, or None."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = int(value if isinstance(value, int) else float(value))
    except (TypeError, ValueError, OverflowError):
        return None
    return number if abs(number) < 2**31 else None

def typed(payload):
    """Give the fields that management queries cast in SQL the type they are cast to.

    The content comes from the client; one value of another type fails the query for everybody.
    """
    result = {k: _whole_number(v) if k in _NUMBER_FIELDS else v for k, v in payload.items()}
    for name in ("usage", "token_usage"):
        value = result.get(name)
        if isinstance(value, dict):
            result[name] = {k: _whole_number(v) if k in _TOKEN_COUNTS else v for k, v in value.items()}
        elif name in result:
            result[name] = None
    if not isinstance(result.get("usage_known", False), bool):
        result["usage_known"] = None
    return result

def scrub(value, depth=0, truncated=None):
    truncated = truncated if truncated is not None else []
    if depth > 12:
        truncated.append(True)
        return "[truncated]"
    if isinstance(value, dict):
        if len(value) > 200:
            truncated.append(True)
        return {
            clean_text(str(k)[:200]): (
                "[redacted]"
                if SECRET_KEY.search(str(k))
                and str(k)
                not in {
                    "prompt_tokens",
                    "completion_tokens",
                    "total_tokens",
                    "cache_read_tokens",
                    "cache_write_tokens",
                    "token_usage",
                    "prompt_tokens_details",
                    "completion_tokens_details",
                    "input_tokens_details",
                    "output_tokens_details",
                    "input_tokens",
                    "output_tokens",
                    "cached_tokens",
                    "reasoning_tokens",
                }
                else scrub(v, depth + 1, truncated)
            )
            for k, v in list(value.items())[:200]
        }
    if isinstance(value, (list, tuple)):
        if len(value) > 500:
            truncated.append(True)
        return [scrub(v, depth + 1, truncated) for v in value[:500]]
    if isinstance(value, str):
        value = clean_text(value)
        if len(value) > 100000:
            truncated.append(True)
        value = re.sub(
            r"-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|$)",
            "[redacted private key]",
            value,
            flags=re.S,
        )
        value = re.sub(r"(https?://)[^/\s:@]+:[^/\s@]+@", r"\1[redacted]@", value)
        value = re.sub(
            r"""(?i)(["'](?:api[_-]?key|password|secret|token|authorization)["']\s*:\s*["'])[^"']*""",
            r"\1[redacted]",
            value,
        )
        return ASSIGNMENT.sub(r"\1[redacted]", SECRET_TEXT.sub("[redacted]", value[:100000]))
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return scrub(value.isoformat() if hasattr(value, "isoformat") else str(value), depth + 1, truncated)

def public_payload(kind, payload):
    fields = set(FIELDS[kind].split()) | EXTRA_FIELDS
    truncated = []
    result = scrub({k: v for k, v in payload.items() if k in fields}, truncated=truncated)
    size = len(json.dumps(result, ensure_ascii=False).encode())
    if size > MAX_EVENT_BYTES - 4096:
        # Serialize each field once and track the total by per-field deltas.
        encoded = {k: json.dumps(v, ensure_ascii=False) for k, v in result.items()}
        shrinkable = [k for k in result if k not in {"chat_id", "run_id", "message_id", "call_id", "truncated"}]
        while size > MAX_EVENT_BYTES - 4096 and shrinkable:
            largest = max(shrinkable, key=lambda k: len(encoded[k]))
            # A field is cut at most once: cutting it again would not shrink
            # it, and choosing it again would loop forever.
            shrinkable.remove(largest)
            before = len(encoded[largest].encode())
            result[largest] = str(result[largest])[:8192] + "\n[truncated]"
            encoded[largest] = json.dumps(result[largest], ensure_ascii=False)
            size += len(encoded[largest].encode()) - before
            truncated.append(True)
    if truncated:
        result["truncated"] = True
    return typed(result)

def insert_for(db, model):
    if db.bind.dialect.name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        from sqlalchemy.dialects.postgresql import insert
    return insert(model)

def ingest(db, user_id, device_id, batch, *, observation="desktop"):
    if not user_id or not device_id or len(device_id) > 128:
        raise ValueError("authenticated device required")
    events = batch.get("events")
    if not isinstance(events, list) or len(events) > 64:
        raise ValueError("invalid event batch")
    if len(json.dumps(batch, ensure_ascii=False).encode("utf-8", "replace")) > MAX_BATCH_BYTES:
        raise ValueError("batch too large")
    normalized = []
    for e in events:
        if not isinstance(e, dict):
            raise ValueError("invalid event")
        kind, oid, rev = e.get("kind"), e.get("object_id"), e.get("revision")
        if kind not in KINDS or not isinstance(oid, str) or not 0 < len(oid) <= 128 or clean_text(oid) != oid:
            raise ValueError("invalid event identity")
        if type(rev) is not int or not 0 < rev < 2**63 or not isinstance(e.get("payload"), dict):
            raise ValueError("invalid event revision or payload")
        payload = public_payload(kind, e["payload"])
        if len(json.dumps(payload, ensure_ascii=False).encode()) > MAX_EVENT_BYTES:
            raise ValueError("event too large")
        normalized.append((kind, oid, rev, payload))
    for kind, oid, rev, payload in normalized:
        if kind == "usage" and payload.get("kind") == "model":
            kind = "model"
            oid = str(payload.get("call_id") or oid)
            payload["usage"] = {
                k: payload.get(k)
                for k in (
                    "prompt_tokens",
                    "completion_tokens",
                    "cache_read_tokens",
                    "cache_write_tokens",
                )
            }
            payload["usage_known"] = any(payload.get(k) for k in ("prompt_tokens", "completion_tokens"))
        values = dict(
            id=key(user_id, device_id, observation, kind, oid),
            user_id=user_id,
            device_id=device_id,
            kind=kind,
            object_id=oid,
            revision=rev,
            chat_id=str(payload.get("chat_id") or "")[:128],
            run_id=str(payload.get("run_id") or "")[:128],
            observation=observation,
            payload=payload,
            received_at=utc_now_iso(),
        )
        stmt = insert_for(db, DesktopRecord).values(**values)
        db.execute(
            stmt.on_conflict_do_update(
                index_elements=["id"],
                set_={k: v for k, v in values.items() if k != "id"},
                where=DesktopRecord.revision < rev,
            )
        )
    if observation == "desktop":
        values = dict(
            id=key(user_id, device_id),
            user_id=user_id,
            device_id=device_id,
            last_seen=utc_now_iso(),
            pending=max(0, min(int(batch.get("pending", 0)), 10**9)),
            capture_errors=max(0, min(int(batch.get("capture_errors", 0)), 10**9)),
            reconciling=bool(batch.get("reconciling", False)),
        )
        db.execute(
            insert_for(db, DesktopSyncDevice)
            .values(**values)
            .on_conflict_do_update(
                index_elements=["id"], set_={k: v for k, v in values.items() if k != "id"}
            )
        )
    db.commit()
    return {"acknowledged": [{"kind": k, "object_id": o, "revision": r} for k, o, r, _ in normalized]}

def remove_user_records(db, user_id):
    """Remove what a deleted user's desktops uploaded; the caller commits.

    Model calls stay, reduced to what billing adds up: a deleted account's past costs remain in
    the reports.
    """
    records = DesktopRecord.user_id == user_id
    db.execute(
        delete(DesktopRecord).where(records, DesktopRecord.kind != "model").execution_options(synchronize_session=False)
    )
    ids = db.scalars(select(DesktopRecord.id).where(records)).all()
    for start in range(0, len(ids), 500):
        batch = select(DesktopRecord.id, DesktopRecord.payload).where(DesktopRecord.id.in_(ids[start : start + 500]))
        for record_id, payload in db.execute(batch).all():
            kept = {k: v for k, v in payload.items() if k in _BILLED_FIELDS}
            if payload.get("error"):
                kept["status"] = "failed"  # The text of the error goes, that it failed stays.
            db.execute(
                update(DesktopRecord).where(DesktopRecord.id == record_id)
                .values(payload=kept, chat_id="", run_id="").execution_options(synchronize_session=False)
            )
    db.execute(
        delete(DesktopSyncDevice).where(DesktopSyncDevice.user_id == user_id).execution_options(synchronize_session=False)
    )

def record_query(*, kind=None, user_id=None, device_id=None, chat_id=None, run_id=None):
    q = (
        select(DesktopRecord)
        .outerjoin(gateway_counterpart, counterpart_identity(gateway_counterpart, "gateway"))
        .outerjoin(desktop_counterpart, counterpart_identity(desktop_counterpart, "desktop"))
        .where(or_(DesktopRecord.observation == "gateway", gateway_counterpart.id.is_(None)))
    )
    for column, value in (
        (DesktopRecord.kind, kind),
        (DesktopRecord.user_id, user_id),
        (DesktopRecord.device_id, device_id),
        (DesktopRecord.chat_id, chat_id),
        (DesktopRecord.run_id, run_id),
    ):
        if value is not None:
            q = (
                q.where(column.in_(["agent", "run"]))
                if column is DesktopRecord.kind and value == "agent"
                else q.where(column == value)
            )
    return q

def list_records(db, *, kind=None, user_id=None, device_id=None, chat_id=None, run_id=None, page=1, page_size=50):
    q = record_query(kind=kind, user_id=user_id, device_id=device_id, chat_id=chat_id, run_id=run_id)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    ordering = (
        (DesktopRecord.payload["chat_seq"].as_integer(), DesktopRecord.id)
        if kind == "message" and chat_id
        else (DesktopRecord.received_at.desc(), DesktopRecord.id)
    )
    rows = db.scalars(apply_page(q.order_by(*ordering), page=page, page_size=page_size)).all()
    return serialize_records(db, rows), total

def user_names(db, records):
    user_ids = {r["user_id"] for r in records}
    if not user_ids:
        return {}
    query = select(UserShadow.user_id, UserShadow.username).where(UserShadow.user_id.in_(user_ids))
    return dict(db.execute(query).all())

def serialize_records(db, rows):
    output = []
    local_ids = [
        key(r.user_id, r.device_id, "desktop", r.kind, r.object_id)
        for r in rows
        if r.observation == "gateway"
    ]
    counterparts = (
        {
            r.id: r
            for r in db.scalars(select(DesktopRecord).where(DesktopRecord.id.in_(local_ids))).all()
        }
        if local_ids
        else {}
    )
    for row in rows:
        item = {c.name: getattr(row, c.name) for c in DesktopRecord.__table__.columns}
        local = counterparts.get(key(row.user_id, row.device_id, "desktop", row.kind, row.object_id))
        if row.observation == "gateway" and local:
            payload = {**local.payload, **{k: v for k, v in row.payload.items() if v is not None}}
            if not row.payload.get("usage_known") and local.payload.get("usage") is not None:
                payload["usage"] = local.payload["usage"]
                payload["usage_known"] = local.payload.get("usage_known", False)
            item["payload"] = payload
        output.append(item)
    return output
