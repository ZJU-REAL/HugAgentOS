"""Database authority for command ownership, output cursors and delivery."""

import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import UserShadow
from core.foundation.db.models.command import CommandTask
from core.foundation.db.reserved_chats import runtime_chat
from core.foundation.infra import change_signal
from core.workspace.sandbox.constants import (
    COMMAND_LEASE_SECONDS,
    COMMAND_LIVE_STATUSES,
    COMMAND_TERMINAL_STATUSES,
)
from sqlalchemy import func, update

LOG_CHARS = 262144
LAUNCH_LEASE_SECONDS = 120


def view(row):
    return {c.name: getattr(row, c.name) for c in row.__table__.columns}


def can_edit(db, chat_id, user_id):
    from core.chat.service import ChatService

    service = ChatService(db)
    pair = (
        service.get_runtime_session_with_access
        if runtime_chat(chat_id)
        else service.get_session_with_access
    )(chat_id, user_id)
    return pair is not None and pair[1] in ("admin", "edit")


def create(req, chat_id, source_run_id, owner=None, process_id=None):
    with SessionLocal() as db:
        # Serialize the per-user limit and adoption across all of their chats.
        actor = db.execute(
            update(UserShadow)
            .where(UserShadow.user_id == (req.user_id or ""))
            .values(username=UserShadow.username)
        )
        if actor.rowcount != 1 or not can_edit(db, chat_id, req.user_id or ""):
            raise PermissionError("Conversation is not available to this user")
        existing = (
            db.query(CommandTask)
            .filter_by(
                user_id=req.user_id or "", sandbox_session_id=req.session_id, process_id=process_id
            )
            .first()
            if process_id
            else None
        )
        if existing:
            return {**view(existing), "created": False}
        if (
            db.query(CommandTask)
            .filter_by(user_id=req.user_id or "")
            .filter(CommandTask.status.in_(COMMAND_LIVE_STATUSES))
            .count()
            >= 64
        ):
            raise RuntimeError("Too many live commands")
        row = CommandTask(
            task_id="cmd_" + uuid.uuid4().hex,
            chat_id=chat_id,
            user_id=req.user_id or "",
            sandbox_session_id=req.session_id,
            source_run_id=source_run_id,
            command=req.script_content,
            owner=owner,
            lease_until=time.time() + LAUNCH_LEASE_SECONDS,
            process_id=process_id,
            deadline_at=time.time() + req.timeout if req.timeout else None,
        )
        db.add(row)
        db.flush()
        created = {**view(row), "created": True}  # before the commit expires the row
        db.commit()
        return created


def snapshot(task_id):
    with SessionLocal() as db:
        row = db.get(CommandTask, task_id)
        if row is None:
            raise LookupError("Command task does not exist")
        return view(row)


def _facts(db, task_id, *columns):
    """Some columns of a command: a whole row carries up to half a million characters of output."""
    row = db.query(*columns).filter(CommandTask.task_id == task_id).first()
    if row is None:
        raise LookupError("Command task does not exist")
    return row


def _require_owner(row, user_id, session_id):
    if (row.user_id, row.sandbox_session_id) != (user_id or "", session_id):
        raise PermissionError("Command task does not belong to this user and sandbox")


def owned_status(task_id, user_id, session_id):
    """The command's status; refuses a command of another user or sandbox."""
    with SessionLocal() as db:
        row = _facts(
            db, task_id, CommandTask.user_id, CommandTask.sandbox_session_id, CommandTask.status
        )
    _require_owner(row, user_id, session_id)
    return row.status


def control(task_id):
    """What the collector checks before each observation, without the output.

    None when the command or its conversation is gone or no longer editable.
    """
    with SessionLocal() as db:
        row = (
            db.query(
                CommandTask.chat_id,
                CommandTask.user_id,
                CommandTask.status,
                CommandTask.owner,
                CommandTask.cancel_requested,
                CommandTask.deadline_at,
                CommandTask.execution_ref,
            )
            .filter(CommandTask.task_id == task_id)
            .first()
        )
        if row is None or not can_edit(db, row.chat_id, row.user_id):
            return None
        return dict(row._mapping)


@contextmanager
def locked(task_id):
    with SessionLocal() as db:
        # The first UPDATE serializes mutations on PostgreSQL and SQLite.
        result = db.execute(
            update(CommandTask)
            .where(CommandTask.task_id == task_id)
            .values(version=CommandTask.version + 1)
        )
        if result.rowcount != 1:
            raise LookupError("Command task does not exist")
        row = db.get(CommandTask, task_id)
        was_pending = row.notice_status == "pending"
        yield db, row
        # Every mutation goes through here, so this is where a notice turns pending.
        if not was_pending and row.notice_status == "pending":
            change_signal.announce_on_commit(
                db, change_signal.command_notice_key(row.user_id, row.chat_id)
            )
        db.commit()


def _append(row, stream, text):
    current = getattr(row, stream) + (text or "")
    removed = max(0, len(current) - LOG_CHARS)
    setattr(row, stream, current[removed:])
    setattr(row, stream + "_base", getattr(row, stream + "_base") + removed)


# Provider facts that move on every observation. ``_read`` derives the current value.
_CLOCK_KEYS = ("execution_time_ms", "observed_at")


def _metadata(current, result):
    if "execution_time_ms" in result:
        result = {**result, "observed_at": time.time()}
    return {
        **current,
        **{
            key: result[key]
            for key in ("output_files", "lifetime_note", "stdin_supported", *_CLOCK_KEYS)
            if key in result
        },
    }


def _settled(metadata):
    return {key: value for key, value in metadata.items() if key not in _CLOCK_KEYS}


def _record(row, result):
    """Add one observation to the command, and settle it when it reports the end."""
    metadata = _metadata(row.result_metadata, result)
    metadata["output_omitted_chars"] = metadata.get("output_omitted_chars", 0) + result.get(
        "output_omitted_chars", 0
    )
    row.result_metadata = metadata
    if row.execution_ref is not None and "execution_cursor" in result:
        row.execution_ref = {**row.execution_ref, "cursor": result["execution_cursor"]}
    _append(row, "stdout", result.get("stdout", ""))
    _append(row, "stderr", result.get("stderr", ""))
    if result.get("status") == "exited" or result.get("error"):
        row.status = (
            "failed" if result.get("error") or result.get("exit_code") != 0 else "completed"
        )
        row.exit_code = result.get("exit_code")
        row.error = str(result.get("error") or "")[:4000]
        row.finished_at = datetime.now(timezone.utc)
        row.notice_status = "pending" if row.background else "none"


def attach(task_id, owner, result, reference):
    """Record a launch; returns the command's status and the first payload for the model."""
    with locked(task_id) as (_, row):
        if row.status != "starting" or row.owner not in (None, owner):
            raise RuntimeError("Command launch ownership lost")
        row.owner, row.lease_until = owner, time.time() + COMMAND_LEASE_SECONDS
        row.process_id = result.get("session_id")
        row.execution_ref = reference
        if result.get("deadline_at") is not None:
            row.deadline_at = result["deadline_at"]
        row.background = result.get("status") == "running"
        row.status = "running"
        _record(row, result)
        return row.status, _read(row, "model", consume_notice=False)


def _collect_quiet(task_id, owner, result):
    """Record an observation that brought nothing new, without loading the output.

    False when there is something to record, or the lease is no longer held.
    """
    if (
        result.get("status") != "running"
        or result.get("error")
        or result.get("stdout")
        or result.get("stderr")
        or result.get("output_omitted_chars")
    ):
        return False
    with SessionLocal() as db:
        row = _facts(
            db,
            task_id,
            CommandTask.execution_ref,
            CommandTask.result_metadata,
            CommandTask.owner,
            CommandTask.lease_until,
            CommandTask.status,
        )
        if row.execution_ref is not None and (
            result.get("execution_cursor", row.execution_ref.get("cursor"))
            != row.execution_ref.get("cursor")
        ):
            return False
        now = time.time()
        metadata = {"output_omitted_chars": 0, **_metadata(row.result_metadata, result)}
        if (
            _settled(metadata) == _settled(row.result_metadata)
            and row.owner == owner
            and row.status in COMMAND_LIVE_STATUSES
            and row.lease_until > now + COMMAND_LEASE_SECONDS / 2
        ):
            return True  # nothing to write; ``renew_owned`` keeps the lease of a quiet command
        renewed = db.execute(
            update(CommandTask)
            .where(
                CommandTask.task_id == task_id,
                CommandTask.owner == owner,
                CommandTask.lease_until >= now,
                CommandTask.status.in_(COMMAND_LIVE_STATUSES),
            )
            .values(
                version=CommandTask.version + 1,
                lease_until=now + COMMAND_LEASE_SECONDS,
                result_metadata=metadata,
            ),
            execution_options={"synchronize_session": False},
        )
        db.commit()
        return renewed.rowcount == 1


def collect(task_id, owner, result):
    """Record one observation; returns whether the command is still live."""
    if _collect_quiet(task_id, owner, result):
        return True
    with locked(task_id) as (_, row):
        if row.owner != owner or row.lease_until < time.time():
            raise RuntimeError("Command execution lease lost")
        if row.status not in COMMAND_LIVE_STATUSES:
            return False
        row.lease_until = time.time() + COMMAND_LEASE_SECONDS
        _record(row, result)
        return row.status in COMMAND_LIVE_STATUSES


def finish(task_id, status, error="", *, owner=None):
    with locked(task_id) as (_, row):
        if owner is not None and row.owner != owner:
            raise RuntimeError("Command execution lease lost")
        if row.status in COMMAND_TERMINAL_STATUSES:
            return
        row.status, row.error = status, str(error)[:4000]
        row.finished_at = datetime.now(timezone.utc)
        row.notice_status = "pending" if row.background else "none"


def claim(task_id, owner):
    with locked(task_id) as (_, row):
        if row.status not in COMMAND_LIVE_STATUSES or row.lease_until > time.time():
            return False
        row.owner, row.lease_until = owner, time.time() + COMMAND_LEASE_SECONDS
        return True


def pending_recovery():
    with SessionLocal() as db:
        return [
            view(r)
            for r in db.query(CommandTask)
            .filter(
                CommandTask.status.in_(COMMAND_LIVE_STATUSES),
                CommandTask.lease_until <= time.time(),
            )
            .limit(64)
        ]


def read(task_id, user_id, session_id, *, consumer="model", consume_notice=True):
    with locked(task_id) as (_, row):
        _require_owner(row, user_id, session_id)
        return _read(row, consumer, consume_notice=consume_notice)


def _read(row, consumer, *, consume_notice):
    """The output ``consumer`` has not seen yet, inside the transaction that holds ``row``."""
    readers = dict(row.readers)
    previous = readers.get(consumer, {})
    result = {
        **row.result_metadata,
        "task_id": row.task_id,
        "session_id": row.task_id,
        "status": "running" if row.status in COMMAND_LIVE_STATUSES else "exited",
        "task_status": row.status,
        "exit_code": row.exit_code,
        "error": row.error or "",
        "background": row.background,
    }
    observed_at = result.pop("observed_at", None)
    if observed_at is not None and row.status in COMMAND_LIVE_STATUSES:
        result["execution_time_ms"] += max(0, int((time.time() - observed_at) * 1000))
    upstream_omitted = row.result_metadata.get("output_omitted_chars", 0)
    omitted = max(0, upstream_omitted - previous.get("provider_omitted_chars", 0))
    cursor = {"provider_omitted_chars": upstream_omitted}
    for stream in ("stdout", "stderr"):
        base, text = getattr(row, stream + "_base"), getattr(row, stream)
        position = previous.get(stream, 0)
        omitted += max(0, base - position)
        result[stream] = text[max(0, position - base) :]
        cursor[stream] = base + len(text)
    if consumer is not None:
        readers[consumer] = cursor
        row.readers = readers
    result["output_omitted_chars"] = omitted
    if row.status in COMMAND_LIVE_STATUSES:
        result["next"] = (
            "Completion will notify this chat. Do independent work; do not poll or restart. If no independent work remains, end this response once; completion will resume this chat."
        )
    if (
        consume_notice
        and row.status in COMMAND_TERMINAL_STATUSES
        and row.notice_status == "pending"
    ):
        row.notice_status = "consumed"
    return result


def list_owned(user_id, chat_id):
    with SessionLocal() as db:
        # Polled every few seconds by each open page: only the columns it shows.
        query = (
            db.query(
                CommandTask.task_id,
                func.substr(CommandTask.command, 1, 200).label("command"),
                CommandTask.status,
                CommandTask.exit_code,
                CommandTask.notice_run_id,
                CommandTask.created_at,
                CommandTask.background,
            )
            .filter(CommandTask.user_id == user_id, CommandTask.chat_id == chat_id)
            .order_by(CommandTask.created_at.desc())
        )
        rows = query.filter(CommandTask.status.in_(COMMAND_LIVE_STATUSES)).all()
        rows += query.filter(CommandTask.status.in_(COMMAND_TERMINAL_STATUSES)).limit(50).all()
        return [
            {
                "task_id": r.task_id,
                "command": r.command,
                "status": r.status,
                "exit_code": r.exit_code,
                "notice_run_id": r.notice_run_id,
                "created_at": r.created_at.isoformat(),
                "background": bool(r.background),
            }
            for r in rows
        ]


def pending_notices(after=None):
    """Read every second while a notice waits for its chat, so without the commands' output."""
    with SessionLocal() as db:
        query = db.query(
            CommandTask.task_id,
            CommandTask.chat_id,
            CommandTask.user_id,
            CommandTask.source_run_id,
            CommandTask.status,
            CommandTask.exit_code,
            CommandTask.notice_status,
        ).filter(CommandTask.notice_status.in_(("pending", "reserved")))
        if after is not None:
            query = query.filter(CommandTask.task_id > after)
        return [dict(r._mapping) for r in query.order_by(CommandTask.task_id).limit(50)]


def resolve_id(process_id, user_id, session_id):
    """The task id behind a task id or a bare process id the caller owns."""
    if process_id.startswith("cmd_"):
        owned_status(process_id, user_id, session_id)
        return process_id
    with SessionLocal() as db:
        row = (
            db.query(CommandTask.task_id)
            .filter_by(process_id=process_id, user_id=user_id or "", sandbox_session_id=session_id)
            .first()
        )
    if row is None:
        raise LookupError("Process is not managed; adopt it before reading")
    return row.task_id


def control_result(task_id, owner, status, error, suppress_notice, result):
    """Settle a command this worker stopped, together with its last output."""
    with locked(task_id) as (_, row):
        if row.owner != owner:
            raise RuntimeError("Command execution lease lost")
        _record(row, result)
        row.status, row.error = status, error
        row.finished_at = datetime.now(timezone.utc)
        row.notice_status = "consumed" if suppress_notice else "pending"


def request_cancel(task_id):
    with locked(task_id) as (_, row):
        if row.status in COMMAND_LIVE_STATUSES:
            row.cancel_requested = True


def release_lease(task_id, owner):
    with locked(task_id) as (_, row):
        if row.owner == owner:
            row.lease_until = 0


def save_recovery(task_id, owner, result, reference):
    with locked(task_id) as (_, row):
        if row.owner != owner:
            raise RuntimeError("Command execution lease lost")
        row.process_id = result.get("session_id")
        row.execution_ref = reference
        _record(row, result)
        return view(row)


def has_pending(chat_id, user_id):
    with SessionLocal() as db:
        return (
            db.query(CommandTask.task_id)
            .filter_by(chat_id=chat_id, user_id=user_id, notice_status="pending")
            .first()
            is not None
        )


def renew_launch(task_id, owner):
    with locked(task_id) as (_, row):
        if row.owner != owner or row.status != "starting":
            raise RuntimeError("Command launch ownership lost")
        row.lease_until = time.time() + LAUNCH_LEASE_SECONDS


def renew_owned(task_ids, owner):
    """Keep live local handles fenced even while output/stop RPCs are blocked."""
    now = time.time()
    with SessionLocal() as db:
        db.execute(
            update(CommandTask)
            .where(
                CommandTask.task_id.in_(task_ids),
                CommandTask.owner == owner,
                CommandTask.status.in_(COMMAND_LIVE_STATUSES),
                CommandTask.lease_until > now,
            )
            .values(lease_until=now + COMMAND_LEASE_SECONDS)
        )
        db.commit()
