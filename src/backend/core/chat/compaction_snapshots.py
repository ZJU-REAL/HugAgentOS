"""Capture the message snapshot a compaction summarises and hold its writer lease."""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Optional

from core.chat import compaction_types, inflight
from core.db.models import ChatCompactionState, ChatMessage, ChatRun, ChatSession
from core.infra.time import as_utc, utc_now
from core.llm.context.compaction import is_compact_command
from core.runs.constants import LIVE_STATUSES
from sqlalchemy import or_

logger = logging.getLogger(__name__)


def compaction_lease_held(state) -> bool:
    """Whether another compactor holds the chat's compaction lease right now."""
    if state is None or not state.lease_owner:
        return False
    now = utc_now()
    return (as_utc(state.lease_expires_at) or now) > now


def ensure_message_sequences(self, chat_id: str) -> None:
    """Repair legacy/direct ORM rows lacking chat_seq under FOR NO KEY UPDATE."""
    from sqlalchemy import func

    chat = (
        self.db.query(ChatSession)
        .filter(ChatSession.chat_id == chat_id)
        .with_for_update(key_share=True)
        .one_or_none()
    )
    if chat is None:
        return
    max_seq = int(self.db.query(func.max(ChatMessage.chat_seq)).filter(ChatMessage.chat_id == chat_id).scalar() or 0)
    next_seq = max(int(chat.next_message_seq or 1), max_seq + 1)
    missing = (
        self.db.query(ChatMessage)
        .filter(ChatMessage.chat_id == chat_id, ChatMessage.chat_seq.is_(None))
        .order_by(ChatMessage.created_at, ChatMessage.message_id)
        .all()
    )
    for row in missing:
        row.chat_seq = next_seq
        next_seq += 1
    chat.next_message_seq = next_seq
    self.db.flush()


def ensure_compaction_state(self, chat_id: str) -> ChatCompactionState:
    state = self.db.get(ChatCompactionState, chat_id)
    if state is not None:
        return state
    checkpoint = self._latest_compaction_checkpoint_fallback(chat_id)
    extra = (checkpoint.extra_data or {}) if checkpoint is not None else {}
    has_watermark = checkpoint is not None and (
        extra.get("covered_seq") is not None or extra.get("covers_up_to_chat_seq") is not None
    )
    state = ChatCompactionState(
        chat_id=chat_id,
        active_checkpoint_id=checkpoint.message_id if has_watermark else None,
        checkpoint_version=int(extra.get("checkpoint_version") or 1) if has_watermark else 0,
        covered_seq=self._checkpoint_covered_seq(checkpoint) if has_watermark else 0,
        updated_at=utc_now(),
    )
    self.db.add(state)
    self.db.flush()
    return state


def acquire_compaction_snapshot(
    self, chat_id: str, *, owner: str, lease_seconds: int
) -> Optional[compaction_types.CompactionSnapshot]:
    """Capture an exact source watermark and acquire a short-lived lease."""
    try:
        return self._acquire_compaction_snapshot(chat_id, owner=owner, lease_seconds=lease_seconds)
    except BaseException:
        try:
            self.db.rollback()
        except Exception:  # noqa: BLE001
            logger.exception("[compaction] rollback failed after a snapshot error (chat=%s)", chat_id)
        raise


def _live_run_answers(db, chat_id: str) -> tuple[set, set]:
    """The runs still writing into a chat: their ids, and the answers they were admitted with.

    A cancelled run keeps its writer slot until its worker has stored the partial answer.
    """
    runs = (
        db.query(ChatRun.run_id, ChatRun.message_id)
        .filter(
            ChatRun.chat_id == chat_id,
            or_(ChatRun.status.in_(LIVE_STATUSES), ChatRun.writer_slot.is_not(None)),
        )
        .all()
    )
    return {run.run_id for run in runs}, {run.message_id for run in runs}


def _split_running_answer(rows: list, live_run_ids: set, live_answer_ids: set) -> tuple[list, Optional[str]]:
    """The rows before the first answer a live run is still writing, and that answer's id.

    The row exists, empty, from the moment its run is admitted. Covering it would hide
    everything the run writes into it afterwards, the final answer included. A ``/compact``
    command's own reply is covered like the command: neither ever reaches the model.
    """
    in_command_turn = False
    for index, row in enumerate(rows):
        if row.role == "user":
            in_command_turn = is_compact_command(row.content or "")
        elif row.role == "assistant" and not in_command_turn:
            owner = inflight.marker(row.extra_data)
            if row.message_id in live_answer_ids or (owner and owner["run_id"] in live_run_ids):
                return rows[:index], row.message_id
    return rows, None


def acquire_compaction_snapshot_impl(
    self, chat_id: str, *, owner: str, lease_seconds: int
) -> Optional[compaction_types.CompactionSnapshot]:
    from core.llm.constants import KIND_COMPACTION

    self._ensure_message_sequences(chat_id)
    state = self._ensure_compaction_state(chat_id)
    if compaction_lease_held(state):
        self.db.rollback()
        return None
    now = utc_now()

    checkpoint = self.db.get(ChatMessage, state.active_checkpoint_id) if state.active_checkpoint_id else None
    if checkpoint is None and state.covered_seq:
        # The foreign key empties the pointer when its row is deleted. Without a checkpoint
        # nothing is summarised, so nothing counts as covered either.
        state.covered_seq = 0
        self.db.flush()
    replacement_history = (
        tuple(dict(item) for item in ((checkpoint.extra_data or {}).get("replacement_history") or []))
        if checkpoint is not None
        else ()
    )
    # Before the rows: a run that ends in between still counts as writing, so its row cannot
    # be taken half-written for a finished answer.
    live_run_ids, live_answer_ids = _live_run_answers(self.db, chat_id)
    candidates = (
        self.db.query(
            ChatMessage.message_id, ChatMessage.chat_seq, ChatMessage.role,
            ChatMessage.content, ChatMessage.extra_data,
        )
        .filter(ChatMessage.chat_id == chat_id, ChatMessage.chat_seq > int(state.covered_seq or 0))
        .order_by(ChatMessage.chat_seq)
        .all()
    )
    source_models, running_answer_id = _split_running_answer(
        [
            row for row in candidates
            if not (row.role == "system" and (row.extra_data or {}).get("kind") == KIND_COMPACTION)
        ],
        live_run_ids,
        live_answer_ids,
    )
    if not source_models:
        self.db.rollback()
        return None

    source_rows = tuple(
        compaction_types.CompactionSourceRow(
            message_id=row.message_id,
            chat_seq=int(row.chat_seq or 0),
            role=row.role,
            content=row.content,
            extra_data=dict(row.extra_data or {}),
        )
        for row in source_models
    )
    covered_seq = max(row.chat_seq for row in source_rows)
    base_version = int(state.checkpoint_version or 0)
    base_covered_seq = int(state.covered_seq or 0)

    updated = (
        self.db.query(ChatCompactionState)
        .filter(
            ChatCompactionState.chat_id == chat_id,
            ChatCompactionState.checkpoint_version == base_version,
            (
                ChatCompactionState.lease_owner.is_(None)
                | (ChatCompactionState.lease_expires_at <= now)
                | (ChatCompactionState.lease_owner == owner)
            ),
        )
        .update(
            {
                ChatCompactionState.lease_owner: owner,
                ChatCompactionState.lease_expires_at: now + timedelta(seconds=max(1, lease_seconds)),
                ChatCompactionState.updated_at: now,
            },
            synchronize_session=False,
        )
    )
    if updated != 1:
        self.db.rollback()
        return None
    base_checkpoint_id = checkpoint.message_id if checkpoint is not None else None
    self.db.commit()
    return compaction_types.CompactionSnapshot(
        chat_id=chat_id,
        owner=owner,
        base_checkpoint_id=base_checkpoint_id,
        base_checkpoint_version=base_version,
        base_covered_seq=base_covered_seq,
        covered_seq=covered_seq,
        replacement_history=replacement_history,
        source_rows=source_rows,
        source_message_ids=tuple(row.message_id for row in source_rows),
        source_message_seqs=tuple(row.chat_seq for row in source_rows),
        running_answer_id=running_answer_id,
    )


def release_compaction_lease(self, chat_id: str, *, owner: str) -> bool:
    updated = (
        self.db.query(ChatCompactionState)
        .filter(ChatCompactionState.chat_id == chat_id, ChatCompactionState.lease_owner == owner)
        .update(
            {
                ChatCompactionState.lease_owner: None,
                ChatCompactionState.lease_expires_at: None,
                ChatCompactionState.updated_at: utc_now(),
            },
            synchronize_session=False,
        )
    )
    self.db.commit()
    return updated == 1
