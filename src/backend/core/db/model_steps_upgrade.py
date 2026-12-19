"""Bring stored ``chat_messages.model_steps`` records into their canonical shape, once.

Replay expands a stored record as is (``core.llm.runtime.model_steps``), so every
record must already answer each tool call right after the assistant step that made
it. Records written before that rule could hold a result at the end of the turn, no
result at all (a run that died mid-tool), or the old synthetic text that claimed an
interruption the record could not prove. This rewrites those rows into the stored
shape; rows already in it are left untouched, so running it again changes nothing.

The rule is a frozen copy of ``core.llm.runtime.model_steps.stored_record`` as it stood
when this migration shipped, like any data migration: a later change to the runtime's
rule must not change what a fresh upgrade writes. When it shipped, both produced the
same records (``tests/misc/test_model_steps_upgrade.py`` pins that); a later rule that
old rows do not meet needs its own migration, and replay rebuilds such rows meanwhile,
so none is ever sent unpaired.

Called by the ``stepscanon01`` migration (main chain) and ``ce_0057`` (CE chain).
SQLite databases skip alembic; their startup runs it once as the
``data-repair:stepscanon01`` step, and until a database has run it, replay rebuilds
its old rows on read.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# Rows read and rewritten per round trip.
_BATCH_ROWS = 200

# ── The stored-shape rule of ``harness.steps.v1``, frozen for this migration ──
_STEP_SCHEMA = "harness.steps.v1"
_ASSISTANT = "assistant"
_TOOL_RESULT = "tool_result"
_INTERRUPTED = "interrupted"
_LEGACY_INTERRUPTED_OUTPUT = "[tool call was interrupted before it returned a result]"
_MISSING_RESULT = (
    "[tool result was not recorded; execution outcome is unknown (possibly interrupted)]"
)


def _unknown_outcome(call_id: Any, name: Any) -> dict[str, Any]:
    return {
        "type": "tool_result",
        "id": str(call_id or ""),
        "name": str(name or ""),
        "output": _MISSING_RESULT,
        "state": _INTERRUPTED,
    }


def _answered_at_boundary(steps: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Each call's result right after the assistant step that made it; a missing one unknown."""
    results = {
        str(block.get("id") or ""): block
        for step in steps
        for block in step.get("blocks") or []
        if block.get("type") == "tool_result"
    }
    out: list[dict[str, Any]] = []
    pending: dict[str, Mapping[str, Any]] = {}
    moved: set[str] = set()

    def flush() -> None:
        for call_id, call in pending.items():
            result = results.get(call_id)
            if result is not None:
                moved.add(call_id)
            else:
                result = _unknown_outcome(call_id, call.get("name"))
            out.append({"schema": _STEP_SCHEMA, "kind": _TOOL_RESULT, "blocks": [dict(result)]})
        pending.clear()

    for original in steps:
        step = dict(original)
        blocks = [dict(b) for b in step.get("blocks") or []]
        if step.get("kind") == _ASSISTANT:
            flush()
            pending.update(
                (str(b.get("id") or ""), b) for b in blocks if b.get("type") == "tool_call"
            )
        elif step.get("kind") == _TOOL_RESULT:
            blocks = [
                dict(results.get(str(b.get("id") or ""), b))
                for b in blocks
                if str(b.get("id") or "") not in moved
            ]
            for block in blocks:
                pending.pop(str(block.get("id") or ""), None)
            if not blocks:
                continue
        step["blocks"] = blocks
        out.append(step)
    flush()
    return out


def _upgraded(record: Sequence[Any]) -> list[dict[str, Any]]:
    """``record`` in the stored shape: unreadable entries dropped, legacy text replaced."""
    steps = []
    for step in record:
        if not isinstance(step, Mapping):
            continue
        blocks = []
        for block in step.get("blocks") or []:
            if not isinstance(block, Mapping):
                continue
            if (
                block.get("type") == "tool_result"
                and block.get("state") == _INTERRUPTED
                and block.get("output") == _LEGACY_INTERRUPTED_OUTPUT
            ):
                block = {**block, **_unknown_outcome(block.get("id"), block.get("name"))}
            blocks.append(block)
        steps.append({**step, "blocks": blocks})
    return _answered_at_boundary(steps)


_messages = sa.table(
    "chat_messages",
    sa.column("message_id", sa.String),
    sa.column("model_steps", sa.JSON().with_variant(postgresql.JSONB(), "postgresql")),
)


def canonicalize_stored_model_steps(conn: sa.engine.Connection) -> int:
    """Rewrite every non-canonical stored record; return how many rows changed."""
    if "chat_messages" not in sa.inspect(conn).get_table_names():
        return 0
    changed = 0
    after = ""
    while True:
        rows = conn.execute(
            sa.select(_messages.c.message_id, _messages.c.model_steps)
            .where(_messages.c.message_id > after, _messages.c.model_steps.isnot(None))
            .order_by(_messages.c.message_id)
            .limit(_BATCH_ROWS)
        ).all()
        if not rows:
            return changed
        updates = []
        for message_id, record in rows:
            if not isinstance(record, list):
                continue
            upgraded = _upgraded(record)
            if upgraded != record:
                updates.append({"mid": message_id, "steps": upgraded})
        if updates:
            conn.execute(
                _messages.update()
                .where(_messages.c.message_id == sa.bindparam("mid"))
                .values(model_steps=sa.bindparam("steps")),
                updates,
            )
            changed += len(updates)
        after = rows[-1][0]
