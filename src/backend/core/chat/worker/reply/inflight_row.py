"""One write of the in-flight assistant row: what it carries, and the UPDATE that applies it.

:mod:`inflight_draft` decides what a write contains. Here the arrays it kept are patched in
place, in SQL, so the database keeps their unchanged head and only the new items are sent.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

import core.foundation.db.engine as engine
from core.chat.constants import IN_FLIGHT_KEY
from core.chat.messages import inflight
from core.foundation.db.models import ChatMessage, ChatRun
from core.foundation.db.repository.chat import strip_nul
from core.runs.constants import LIVE_STATUSES
from sqlalchemy import Text, cast, func, literal, literal_column, select, update
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH


class Group(str, Enum):
    """The columns that are written together; see :mod:`inflight_draft`."""

    TEXT = "text"
    CARDS = "cards"
    STEPS = "steps"


@dataclass
class InflightWrite:
    """One captured state of the row: what a single UPDATE will set.

    Captured with references; :meth:`InflightDraft.settle` turns the array
    groups into patches against what the row holds when the write lands.
    """

    message_id: str
    event_offset: int
    groups: frozenset
    content: str
    thinking: Optional[List[Dict[str, Any]]]
    segments: Optional[List[Dict[str, Any]]]
    # Captured: the turn's record and the (stored, display) forms of its cards.
    record: List[Dict[str, Any]] = field(default_factory=list)
    card_forms: List[Tuple[Dict[str, Any], Dict[str, Any]]] = field(default_factory=list)
    # Settled. ``*_keep`` None: the column is set whole (``model_steps``: the
    # record in its canonical stored form). Otherwise the column keeps its first
    # ``*_keep`` items and these replace the rest.
    tool_calls: Optional[List[Dict[str, Any]]] = None
    tool_calls_display: Optional[List[Dict[str, Any]]] = None
    cards_keep: Optional[int] = None
    model_steps: Optional[List[Dict[str, Any]]] = None
    steps_keep: Optional[int] = None
    # Text, settled: a column whose ``*_keep`` equals its new length is left as
    # it is; None sets it to ``stored_*``; otherwise its first ``*_keep``
    # characters (``content``) or items (``thinking``) stay and the rest follows.
    content_keep: Optional[int] = None
    thinking_keep: Optional[int] = None
    # ``metadata.segments``: None sets them whole, else from ``segments_keep``.
    segments_keep: Optional[int] = None
    segments_same: bool = False
    # What the columns hold once this write lands.
    stored_content: str = ""
    stored_thinking: Optional[List[Dict[str, Any]]] = None
    stored_segments: Optional[List[Dict[str, Any]]] = None
    stored_steps: Optional[List[Dict[str, Any]]] = None
    is_markdown: bool = False


def _patched_array(dialect: str, column, keep: int, items: List[Dict[str, Any]]):
    """``column`` (a JSON array) with its items after the first ``keep`` replaced by ``items``.

    Only ``items`` are sent; the database keeps the head. ``keep`` is at least 1.
    """
    added = json.dumps(items, ensure_ascii=False)
    if dialect == "postgresql":
        head = func.jsonb_path_query_array(column, cast(literal(f"$[0 to {keep - 1}]"), JSONPATH))
        return head.op("||", return_type=JSONB)(cast(literal(added), JSONB))
    if dialect == "sqlite":
        # json_each walks the array in order; json() re-reads each kept element
        # as JSON. The head and the new items are spliced as JSON text and
        # json() checks the result.
        head = (
            select(func.json_group_array(func.json(literal_column("value"))))
            .select_from(func.json_each(column))
            .where(literal_column("key") < keep)
            .scalar_subquery()
        )
        if not items:
            return head
        return func.json(func.substr(head, 1, func.length(head) - 1).concat("," + added[1:]))
    raise NotImplementedError(f"in-flight array patch on {dialect}")


def _with_segments(dialect: str, marker: Dict[str, Any], keep: int, items: List[Dict[str, Any]]):
    """``marker`` plus the stored ``segments`` patched from ``keep`` with ``items``."""
    column = ChatMessage.__table__.c.metadata
    small = json.dumps(marker, ensure_ascii=False)
    if dialect == "postgresql":
        stored = column.op("->", return_type=JSONB)(cast(literal("segments"), Text))
        segments = _patched_array(dialect, stored, keep, items)
        return cast(literal(small), JSONB).op("||", return_type=JSONB)(
            func.jsonb_build_object("segments", segments)
        )
    stored = func.json_extract(column, "$.segments")
    return func.json_set(
        func.json(small), "$.segments", func.json(_patched_array(dialect, stored, keep, items))
    )


def _column_values(run_id: str, write: InflightWrite, dialect: str) -> Dict[str, Any]:
    """The columns this write sets: whole, or as a patch of what the row already holds."""
    table = ChatMessage.__table__.c
    marker = strip_nul(
        {
            IN_FLIGHT_KEY: inflight.mark(run_id, "streaming", event_offset=write.event_offset),
            "message_id": write.message_id,
            "run_id": run_id,
            "is_markdown": write.is_markdown,
        }
    )
    values: Dict[str, Any] = {}

    def set_array(name: str, keep: Optional[int], items: Optional[List[Dict[str, Any]]]) -> None:
        values[name] = (
            items if keep is None else _patched_array(dialect, table[name], keep, items or [])
        )

    keep = write.segments_keep
    if keep is None:
        values["extra_data"] = {**marker, "segments": write.stored_segments}
    else:
        values["extra_data"] = _with_segments(dialect, marker, keep, write.stored_segments[keep:])
    if Group.TEXT in write.groups:
        keep = write.content_keep
        if keep is None:
            values["content"] = write.stored_content
        elif keep < len(write.stored_content):
            values["content"] = ChatMessage.content.concat(write.stored_content[keep:])
        keep = write.thinking_keep
        if keep is None:
            values["thinking"] = write.stored_thinking
        elif keep != len(write.stored_thinking or ()):
            set_array("thinking", keep, write.stored_thinking[keep:])
    if Group.CARDS in write.groups:
        set_array("tool_calls", write.cards_keep, write.tool_calls)
        set_array("tool_calls_display", write.cards_keep, write.tool_calls_display)
    if Group.STEPS in write.groups:
        # Stored canonical like every record (a call still running is closed
        # with the unknown-outcome result; see settle), so a row left behind by
        # a run that dies replays as it stands.
        set_array("model_steps", write.steps_keep, write.model_steps)
    return values


def write_row(run_id: str, owner: str, write: InflightWrite) -> bool:
    """Apply one settled write to the row; False when this worker no longer owns the run.

    Blocking — runs in a worker thread. Locks the same run row as the final
    commit before touching its message: an ownership predicate alone can see a
    live lease, wait for the message lock, and then overwrite a final commit
    using that stale view. Only the changed columns are set, and an array
    column only from its first changed item.
    """
    with engine.SessionLocal() as db:
        values = _column_values(run_id, write, db.get_bind().dialect.name)
        live_run = (
            db.query(ChatRun.run_id)
            .filter(
                ChatRun.run_id == run_id,
                ChatRun.lease_owner == owner,
                ChatRun.status.in_(LIVE_STATUSES),
            )
            .with_for_update()
            .first()
        )
        if live_run is None:
            return False
        result = db.execute(
            update(ChatMessage).where(ChatMessage.message_id == write.message_id).values(**values)
        )
        db.commit()
        return result.rowcount > 0
