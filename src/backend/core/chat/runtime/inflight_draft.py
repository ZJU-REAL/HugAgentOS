"""The in-flight assistant row, kept up to date at the cost of what changed.

While a run streams, its assistant row is refreshed so the server always holds
the turn: a reload renders it and resumes the run stream from the stored
``in_flight.event_offset``, and a run that dies leaves it behind as the final
answer (``model_steps`` included, which later turns replay to the model).

The row is written as three column groups, each written only when something in
it changed since the last write:

* ``text``  — ``content`` and ``thinking``;
* ``cards`` — ``tool_calls`` and their history projection
  ``tool_calls_display``;
* ``steps`` — ``model_steps``.

``metadata`` (the in-flight marker, ``segments``) goes with every write: it is
what ties the row to an event offset.

The worker marks the group a chunk changed (:meth:`InflightDraft.mark_text`,
:meth:`InflightDraft.mark_steps`, :meth:`InflightDraft.touch_card`) and writes
only at the boundaries that need durability — a model response that opens tool
calls (before the tools run), a tool's canonical result (before it is
announced) — plus the periodic checkpoint while anything is unwritten. An event
that persists nothing (tool progress, context usage, the plan bar, a sub-agent
event that leaves its card as it was) never causes a write.

What a write costs is what changed:

* a write is captured under the turn's state lock (references, plus a fresh
  stored form for each card that may have changed, made in a worker thread)
  and lands outside it, so the stream keeps flowing while the database works;
* each tool card is turned into its stored form (a deep, NUL-free copy with the
  result bounded for history) once per change of that card, and each model
  step once, when it is recorded (:func:`persistable_step`);
* the record is put in its stored shape only from the first step that can
  still change (``model_steps.GrowingRecord``); the NUL scan covers only the
  segments and thinking blocks that changed, the markdown check only the text
  appended since;
* columns are patched in place: the draft remembers what the last landed
  write stored, keeps the head of each array that is unchanged and sends only
  the items after it (:func:`_patched_array`) — the steps recorded since the
  last write, the cards from the first one that changed, the thinking from the
  block still growing, the segments from the one still growing — and appends
  to ``content`` what streamed since. The record so far, which carries every
  tool's full output, is never re-sent.
"""

from __future__ import annotations

import asyncio
import json
import operator
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import core.chat.inflight as inflight
import core.chat.limits as limits
import core.chat.message_parser as message_parser
import core.db.engine as engine
import core.runs.events.writer as writer
from core.chat.constants import IN_FLIGHT_KEY
from core.db.history_projection import tool_call_for_history
from core.db.models import ChatMessage, ChatRun
from core.db.repository.chat import _strip_nul
from core.infra.text_bounds import bound_result_for_history
from core.llm.runtime.model_steps import GrowingRecord
from core.runs import constants as run_constants
from sqlalchemy import Text, cast, func, literal, literal_column, select, update
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH

_TEXT = "text"
_CARDS = "cards"
_STEPS = "steps"
_ALL = frozenset({_TEXT, _CARDS, _STEPS})
# The unanchored parts of ``message_parser.looks_markdown``; see _Markdown.
_MARKDOWN_ANYWHERE = re.compile(r"\n|```|\*\*")
_MARKDOWN_AT_START = re.compile(r"\s*#\s")
_MARKDOWN_STRADDLE = 2  # The longest unanchored marker spans this many earlier characters.


def persistable_step(step: Dict[str, Any]) -> Dict[str, Any]:
    """The form a model step is stored in, computed once when it is recorded.

    The worker keeps this form (it is what every later write and the final
    commit store), so a checkpoint never walks a recorded step again. Recorded
    steps are never changed afterwards; a step that must change is replaced.
    """
    return _strip_nul(writer._json_safe(step))


def _card_forms(card: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """(stored card, its history projection) for one tool card as it is now.

    In flight a result is stored at history size; the final commit stores the
    full payload. The copy is deep: the live card keeps changing (sub-steps,
    late status) while a write serialises this one in another thread.
    """
    if "result" in card:
        card = {**card, "result": bound_result_for_history(card["result"])[0]}
    stored = _strip_nul(writer._json_safe(card))
    return stored, tool_call_for_history(stored)


def _common_head(old: Sequence[Any], new: Sequence[Any], same: Callable[[Any, Any], bool]) -> int:
    """How many leading items ``old`` and ``new`` share.

    ``same`` is ``operator.eq`` for values (an unchanged item is usually the
    same object, and equality of its members checks identity first) or
    ``operator.is_`` for card forms, which are replaced only when the card changed.
    """
    count = 0
    for a, b in zip(old, new):
        if not same(a, b):
            break
        count += 1
    return count


class _Markdown:
    """``message_parser.looks_markdown`` of a growing answer, scanning only what was appended.

    The check is monotone under appending (every match stays a match), so a
    marked answer stays marked. An unmarked one holds no newline, so its only
    line start is the beginning; an appended marker begins in the appended
    text or at most ``_MARKDOWN_STRADDLE`` characters before it.
    """

    __slots__ = ("_text", "_value")

    def __init__(self) -> None:
        self._text: Optional[str] = None
        self._value = False

    def of(self, text: str) -> bool:
        previous = self._text
        if text is previous:
            return self._value
        if previous is None or not text.startswith(previous):
            value = message_parser.looks_markdown(text)
        elif self._value:
            value = True
        else:
            start = max(0, len(previous) - _MARKDOWN_STRADDLE)
            value = bool(
                _MARKDOWN_ANYWHERE.search(text, start) or _MARKDOWN_AT_START.match(text)
            )
        self._text, self._value = text, value
        return value


def _stripped(items: Optional[List[Any]], memo: Dict[int, Tuple[Any, Any]]) -> Optional[List[Any]]:
    """``_strip_nul(items)``, reusing the result for every item seen by the last call.

    Unchanged items are the same objects from write to write, so only the ones
    added or replaced since are scanned. ``memo`` is rebuilt to hold exactly
    the current items (keeping them alive keeps their ids from being reused).
    """
    old = dict(memo)
    memo.clear()
    if items is None:
        return None
    out = []
    for item in items:
        hit = old.get(id(item))
        clean = hit[1] if hit is not None and hit[0] is item else _strip_nul(item)
        memo[id(item)] = (item, clean)
        out.append(clean)
    return out


class _CardEntry:
    """A tool card and its stored forms; ``fresh`` is cleared when the card may have changed."""

    __slots__ = ("card", "stored", "display", "fresh")

    def __init__(self, card: Dict[str, Any], stored: Dict[str, Any], display: Dict[str, Any]) -> None:
        self.card, self.stored, self.display, self.fresh = card, stored, display, True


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


@dataclass
class InflightDraft:
    """Which parts of the in-flight row changed, and what its array columns hold."""

    _dirty: set = field(default_factory=set)
    # id(card) -> its entry. Holding the card keeps its id from being reused
    # while the entry exists; an entry that is not fresh has its forms remade
    # (and kept, when equal) at the next capture.
    _cards: Dict[int, _CardEntry] = field(default_factory=dict)
    # id(thinking block) -> (block, the copy last captured of it).
    _thinking: Dict[int, Tuple[Dict[str, Any], Dict[str, Any]]] = field(default_factory=dict)
    # Settle-side memos (the landing thread only): the canonical record, the
    # markdown check, and the NUL-free form of each segment and thinking block.
    _record: GrowingRecord = field(default_factory=GrowingRecord)
    _markdown: _Markdown = field(default_factory=_Markdown)
    _clean_segments: Dict[int, Tuple[Any, Any]] = field(default_factory=dict)
    _clean_thinking: Dict[int, Tuple[Any, Any]] = field(default_factory=dict)
    # The message the last landed write went to, and what that write left in
    # its array columns (None: not known, the next write sets them whole).
    _landed_message_id: Optional[str] = None
    _landed_content: Optional[str] = None
    _landed_segments: Optional[List[Dict[str, Any]]] = None
    _landed_thinking: Optional[List[Dict[str, Any]]] = None
    _landed_steps: Optional[List[Dict[str, Any]]] = None
    _landed_cards: Optional[List[Dict[str, Any]]] = None
    # Writes land one at a time, in the order they were captured.
    landing: asyncio.Lock = field(default_factory=asyncio.Lock)

    def mark_text(self) -> None:
        self._dirty.add(_TEXT)

    def mark_steps(self) -> None:
        self._dirty.add(_STEPS)

    def touch_card(self, tool_id: Any) -> None:
        """Cards with this id may have changed (opened, settled, got a sub-step).

        Tool-log helpers only ever change entries carrying the id they were
        given, so re-checking exactly those cards is exact.
        """
        self._dirty.add(_CARDS)
        for entry in self._cards.values():
            if entry.card.get("tool_id") == tool_id:
                entry.fresh = False

    @property
    def dirty(self) -> bool:
        return bool(self._dirty)

    async def capture(self, turn, thinking: Optional[List[Dict[str, Any]]]) -> Optional[InflightWrite]:
        """Take the turn as it is now, for one write; ``thinking`` is its non-empty blocks.

        The caller holds ``turn.state_lock`` for the whole call: the cards that
        may have changed are copied in a worker thread while no chunk can change
        them. Everything else is taken by reference — recorded steps never
        change, strings are immutable — so the whole state is captured even
        when one group changed: a write that lands after an earlier one failed
        must set every column (:meth:`settle`). The changed groups are handed
        to the write; :meth:`restore` puts them back if it does not land.
        """
        message_id = turn.current_message_id
        if message_id != self._landed_message_id:
            self._cards.clear()
            groups = _ALL
        else:
            groups = frozenset(self._dirty)
        if not groups:
            return None
        self._dirty.clear()
        cards = list(turn.tool_calls_log)
        if any(not self._fresh(card) for card in cards):
            await asyncio.to_thread(self._refresh_cards, cards)
        return InflightWrite(
            message_id=message_id,
            event_offset=turn.offsets.last,
            groups=groups,
            content=turn.full_response,
            thinking=self._thinking_copies(thinking),
            segments=turn.segments.snapshot(),
            record=list(turn.model_steps),
            card_forms=[(self._cards[id(card)].stored, self._cards[id(card)].display) for card in cards],
        )

    def _thinking_copies(self, blocks: Optional[List[Dict[str, Any]]]) -> Optional[List[Dict[str, Any]]]:
        """A copy of each block, reused while the block is unchanged (only the last one grows)."""
        old = self._thinking
        self._thinking = {}
        if not blocks:
            return None
        copies = []
        for block in blocks:
            hit = old.get(id(block))
            if hit is not None and hit[0] is block and len(hit[1]) == len(block) and all(
                hit[1].get(key) is value for key, value in block.items()
            ):
                copy = hit[1]
            else:
                copy = dict(block)
            self._thinking[id(block)] = (block, copy)
            copies.append(copy)
        return copies

    def _fresh(self, card) -> bool:
        entry = self._cards.get(id(card))
        return entry is not None and entry.card is card and entry.fresh

    def _refresh_cards(self, cards: List[Dict[str, Any]]) -> None:
        for card in cards:
            if self._fresh(card):
                continue
            stored, display = _card_forms(card)
            entry = self._cards.get(id(card))
            if entry is not None and entry.card is card and entry.stored == stored:
                entry.fresh = True  # The touch changed nothing: keep the forms already written.
            else:
                self._cards[id(card)] = _CardEntry(card, stored, display)

    def settle(self, write: InflightWrite) -> InflightWrite:
        """Turn the captured arrays into patches against what the row holds now.

        Runs in the landing thread, after every earlier write has landed. On
        the message the last write went to, a group whose column would not
        change is dropped from the write. Otherwise (a new message, or an
        earlier write that did not land) what the row holds is not known, and
        every column is set whole.
        """
        same_message = write.message_id == self._landed_message_id
        groups = set(write.groups) if same_message else set(_ALL)
        write.is_markdown = self._markdown.of(write.content)
        kept_thinking, kept_segments = limits.clamp_thinking(write.thinking, write.segments)
        segments = write.stored_segments = _stripped(kept_segments, self._clean_segments)
        old_segments = self._landed_segments if same_message else None
        write.segments_same = same_message and old_segments == segments
        if old_segments and segments:
            write.segments_keep = _common_head(old_segments, segments, operator.eq) or None
        if _TEXT in groups:
            content = write.stored_content = limits.clamp_message_content(write.content)
            thinking = write.stored_thinking = _stripped(kept_thinking, self._clean_thinking)
            old_content = self._landed_content if same_message else None
            old_thinking = self._landed_thinking if same_message else None
            if old_content is not None and content.startswith(old_content) and (old_content or not content):
                write.content_keep = len(old_content)
            if old_content is not None and thinking == old_thinking:
                write.thinking_keep = len(thinking or ())
            elif old_thinking and thinking:
                # Blocks only grow or get appended; anything else (the clamp
                # dropping early blocks) is written whole.
                keep = _common_head(old_thinking, thinking, operator.eq)
                write.thinking_keep = keep if 0 < keep < len(thinking) else None
            if write.content_keep == len(content) and write.thinking_keep == len(thinking or ()):
                groups.discard(_TEXT)
        if _STEPS in groups:
            stored = self._record.of(write.record)
            write.stored_steps = stored
            old = self._landed_steps if same_message else None
            keep = _common_head(old, stored, operator.eq) if old else 0
            if old is not None and keep == len(old) == len(stored):
                groups.discard(_STEPS)
            elif keep:
                write.model_steps, write.steps_keep = stored[keep:], keep
            else:
                write.model_steps = stored or None
        if _CARDS in groups:
            stored_cards = [form[0] for form in write.card_forms]
            old = self._landed_cards if same_message else None
            keep = _common_head(old, stored_cards, operator.is_) if old else 0
            if old is not None and keep == len(old) == len(stored_cards):
                groups.discard(_CARDS)
            else:
                write.cards_keep = keep or None
                write.tool_calls = stored_cards[keep:] or None
                write.tool_calls_display = [form[1] for form in write.card_forms[keep:]] or None
        write.groups = frozenset(groups)
        return write

    def landed(self, write: InflightWrite) -> None:
        if write.message_id != self._landed_message_id:
            self._forget_columns()
        self._landed_message_id = write.message_id
        self._landed_segments = write.stored_segments
        if _TEXT in write.groups:
            self._landed_content = write.stored_content
            self._landed_thinking = write.stored_thinking
        if _STEPS in write.groups:
            self._landed_steps = write.stored_steps
        if _CARDS in write.groups:
            self._landed_cards = [form[0] for form in write.card_forms]

    def restore(self, write: InflightWrite) -> None:
        """The write did not land: its groups are still to be written.

        Whether a failed commit reached the database is not known, so nothing
        is patched against it: the next capture takes every group, and each
        column is set whole until a write lands it again.
        """
        self._dirty.update(write.groups)
        self._landed_message_id = None
        self._forget_columns()

    def _forget_columns(self) -> None:
        self._landed_content = self._landed_thinking = self._landed_segments = None
        self._landed_steps = self._landed_cards = None


def land(run_id: str, owner: str, draft: InflightDraft, write: InflightWrite) -> bool:
    """Settle a captured write and apply it. Blocking: the landing thread runs it."""
    draft.settle(write)
    if not write.groups and write.segments_same:
        return True  # Nothing persisted changed.
    return write_row(run_id, owner, write)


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
    return func.json_set(func.json(small), "$.segments", func.json(_patched_array(dialect, stored, keep, items)))


def write_row(run_id: str, owner: str, write: InflightWrite) -> bool:
    """Apply one settled write to the row; False when this worker no longer owns the run.

    Blocking — runs in a worker thread. Locks the same run row as the final
    commit before touching its message: an ownership predicate alone can see a
    live lease, wait for the message lock, and then overwrite a final commit
    using that stale view. Only the changed columns are set, and an array
    column only from its first changed item.
    """
    marker = _strip_nul(
        {
            IN_FLIGHT_KEY: inflight.mark(run_id, "streaming", event_offset=write.event_offset),
            "message_id": write.message_id,
            "run_id": run_id,
            "is_markdown": write.is_markdown,
        }
    )
    values: Dict[str, Any] = {}
    if write.segments_keep is None:
        values["extra_data"] = {**marker, "segments": write.stored_segments}
    if _TEXT in write.groups:
        if write.content_keep is None:
            values["content"] = write.stored_content
        elif write.content_keep < len(write.stored_content):
            values["content"] = ChatMessage.content.concat(write.stored_content[write.content_keep :])
        if write.thinking_keep is None:
            values["thinking"] = write.stored_thinking
    if _CARDS not in write.groups:
        # Keeps the projection of unchanged cards instead of letting the
        # column's on-update default drop it.
        values["tool_calls_display"] = ChatMessage.tool_calls_display
    elif write.cards_keep is None:
        values["tool_calls"] = write.tool_calls
        values["tool_calls_display"] = write.tool_calls_display
    if _STEPS in write.groups and write.steps_keep is None:
        # Stored canonical like every record (a call still running is closed
        # with the unknown-outcome result; see settle), so a row left behind by
        # a run that dies replays as it stands.
        values["model_steps"] = write.model_steps
    thinking_patch = _TEXT in write.groups and write.thinking_keep not in (
        None,
        len(write.stored_thinking or ()),
    )
    patches = (
        write.segments_keep is not None
        or thinking_patch
        or write.cards_keep is not None
        or write.steps_keep is not None
    )
    with engine.SessionLocal() as db:
        dialect = db.get_bind().dialect.name if patches else ""
        table = ChatMessage.__table__.c
        if write.segments_keep is not None:
            values["extra_data"] = _with_segments(
                dialect,
                marker,
                write.segments_keep,
                write.stored_segments[write.segments_keep :],
            )
        if thinking_patch:
            values["thinking"] = _patched_array(
                dialect,
                table.thinking,
                write.thinking_keep,
                write.stored_thinking[write.thinking_keep :],
            )
        if write.cards_keep is not None:
            values["tool_calls"] = _patched_array(
                dialect, table.tool_calls, write.cards_keep, write.tool_calls or []
            )
            values["tool_calls_display"] = _patched_array(
                dialect, table.tool_calls_display, write.cards_keep, write.tool_calls_display or []
            )
        if write.steps_keep is not None:
            values["model_steps"] = _patched_array(
                dialect, table.model_steps, write.steps_keep, write.model_steps or []
            )
        live_run = (
            db.query(ChatRun.run_id)
            .filter(
                ChatRun.run_id == run_id,
                ChatRun.lease_owner == owner,
                ChatRun.status.in_(run_constants.LIVE_STATUSES),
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
