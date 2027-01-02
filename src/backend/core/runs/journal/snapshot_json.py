"""Write ``chat_runs.recovery_snapshot`` without decoding what it already holds.

The snapshot carries a whole turn's input (tens of megabytes on long chats).
Writers therefore hand the database JSON text, serialised once, and add keys to
a stored snapshot inside the UPDATE instead of reading it back to rewrite it.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from core.foundation.db.models import ChatRun
from sqlalchemy import Text, case, cast, func, literal
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session


def json_safe(value: Any) -> Any:
    """*value* as the database gives it back: plain JSON, with anything else as text."""
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _escaped(value: Any) -> str:
    """JSON text with ASCII escapes, exactly as the column type's own serialiser writes it."""
    return json.dumps(value, default=str)


def _compact(value: Any) -> str:
    """JSON text for a JSONB cast, which stores the value and not its spelling.

    Non-ASCII text goes as is: half the bytes of its escapes, or less. A lone surrogate
    has no UTF-8 form, so a value holding one is escaped and the database judges it.
    """
    text = json.dumps(value, ensure_ascii=False, default=str)
    try:
        text.encode()
    except UnicodeEncodeError:
        return _escaped(value)
    return text


def snapshot_value(db: Session, snapshot: Mapping[str, Any]):
    """The SQL value that stores *snapshot*; anything JSON cannot hold is stored as text."""
    if db.get_bind().dialect.name == "postgresql":
        return cast(literal(_compact(snapshot), Text), JSONB)
    return literal(_escaped(snapshot), Text)


def _object(db: Session, stored):
    """*stored* when it is a JSON object, else an empty one (SQL NULL, JSON ``null``)."""
    if db.get_bind().dialect.name == "postgresql":
        empty = cast(literal("{}", Text), JSONB)
        return case((func.jsonb_typeof(stored) == "object", stored), else_=empty)
    return case((func.json_type(stored) == "object", stored), else_=literal("{}", Text))


def _with_keys(db: Session, stored, patch: Mapping[str, Any]):
    """The JSON object *stored* with the top-level keys of *patch* set."""
    target = _object(db, stored)
    if not patch:
        return target
    if db.get_bind().dialect.name == "postgresql":
        return target.op("||", return_type=JSONB)(snapshot_value(db, patch))
    pairs = [
        item
        for key, value in patch.items()
        for item in (f"$.{json.dumps(key)}", func.json(_escaped(value)))
    ]
    return func.json_set(target, *pairs)


def _member(db: Session, stored, key: str):
    if db.get_bind().dialect.name == "postgresql":
        return stored.op("->", return_type=JSONB)(cast(literal(key), Text))
    return func.json_extract(stored, f"$.{key}")


def _with_member(db: Session, stored, key: str, member):
    """The JSON object *stored* with *key* set to the SQL value *member*."""
    target = _object(db, stored)
    if db.get_bind().dialect.name == "postgresql":
        return target.op("||", return_type=JSONB)(
            func.jsonb_build_object(cast(literal(key), Text), member)
        )
    return func.json_set(target, f"$.{key}", func.json(member))


def merged_snapshot(db: Session, patch: Mapping[str, Any]):
    """The stored snapshot with the top-level keys of *patch* set."""
    return _with_keys(db, ChatRun.recovery_snapshot, patch)


def snapshot_with_context(db: Session, patch: Mapping[str, Any]):
    """The stored snapshot with *patch* set in ``worker_args.context``."""
    snapshot = ChatRun.recovery_snapshot
    worker_args = _member(db, snapshot, "worker_args")
    context = _with_keys(db, _member(db, worker_args, "context"), patch)
    return _with_member(
        db, snapshot, "worker_args", _with_member(db, worker_args, "context", context)
    )
