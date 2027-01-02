"""One-time repairs of stored chat state (migrations ``chatstate01`` / ``ce_chatstate01``).

Earlier releases left three things behind: summaries that hide part of a conversation from the
model, tool previews emptied by unrelated updates, and possibly two evaluations of one answer by
one user. Every step works in small batches, and running it again changes nothing.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from core.foundation.db.history_projection import tool_calls_for_history
from core.foundation.db.models import ChatMessage
from core.foundation.db.models.column_types import JSONType
from core.foundation.db.upgrades.concurrent_indexes import is_invalid, without_lock_timeout
from sqlalchemy.orm import Session

_FEEDBACK_INDEX = "ux_message_feedback_message_user"
_BATCH = 200

_states = sa.table(
    "chat_compaction_states",
    *(
        sa.column(name)
        for name in (
            "chat_id",
            "active_checkpoint_id",
            "checkpoint_version",
            "covered_seq",
            "lease_owner",
            "lease_expires_at",
        )
    ),
)
_messages = sa.table(
    "chat_messages",
    *(
        sa.column(name)
        for name in ("message_id", "chat_id", "chat_seq", "role", "content", "created_at")
    ),
    sa.column("metadata", JSONType),
)
_runs = sa.table(
    "chat_runs",
    *(
        sa.column(name)
        for name in ("run_id", "message_id", "user_message_id", "chat_id", "completed_at")
    ),
)
_feedback = sa.table(
    "message_feedback",
    *(sa.column(name) for name in ("feedback_id", "message_id", "user_id", "updated_at")),
)


def _reset(conn: sa.engine.Connection, condition: Any) -> int:
    """Forget the summary: the messages are all still there and are read, and summarised, again."""
    return conn.execute(
        sa.update(_states)
        .where(condition)
        .values(
            active_checkpoint_id=None,
            covered_seq=0,
            checkpoint_version=_states.c.checkpoint_version + 1,
            lease_owner=None,
            lease_expires_at=None,
        )
    ).rowcount


def _answer_finished_later(checkpoint: Any, covered_seq: Any) -> Any:
    """An answer the summary counts as covered was still being written when it was taken."""
    answer, question = _messages.alias("answer"), _messages.alias("question")
    return (
        sa.select(sa.literal(1))
        .select_from(
            answer.join(
                _runs,
                sa.or_(
                    _runs.c.message_id == answer.c.message_id,
                    sa.and_(
                        _runs.c.chat_id == answer.c.chat_id,
                        _runs.c.run_id == answer.c.metadata["run_id"].as_string(),
                    ),
                ),
            ).outerjoin(question, question.c.message_id == _runs.c.user_message_id)
        )
        .where(
            answer.c.chat_id == checkpoint.c.chat_id,
            answer.c.role == "assistant",
            answer.c.chat_seq <= covered_seq,
            sa.or_(_runs.c.completed_at.is_(None), _runs.c.completed_at > checkpoint.c.created_at),
            # The reply to a /compact command never reaches the model, covered or not.
            sa.func.trim(sa.func.coalesce(question.c.content, "")) != "/compact",
        )
        .exists()
    )


def _history_lost(checkpoint: Any) -> Any:
    """Taken after an edit had deleted the summary it continues from: what that one held is gone."""
    first, base = _messages.alias("first"), _messages.alias("base")
    metadata = checkpoint.c.metadata
    base_version = metadata["base_checkpoint_version"].as_integer()
    earliest = (
        sa.select(sa.func.min(first.c.chat_seq))
        .where(first.c.chat_id == checkpoint.c.chat_id, first.c.role != "system")
        .correlate(checkpoint)
        .scalar_subquery()
    )
    return sa.and_(
        base_version > 0,
        metadata["replacement_manifest"]["source_message_seqs"][0].as_integer() > earliest,
        ~sa.select(sa.literal(1))
        .where(
            base.c.chat_id == checkpoint.c.chat_id,
            base.c.role == "system",
            base.c.metadata["checkpoint_version"].as_integer() == base_version,
        )
        .correlate(checkpoint)
        .exists(),
    )


def repair_compaction_states(conn: sa.engine.Connection) -> int:
    """Drop summaries that hide earlier turns or the end of an answer; return how many chats changed."""
    changed = _reset(
        conn, sa.and_(_states.c.active_checkpoint_id.is_(None), _states.c.covered_seq > 0)
    )
    checkpoint = _messages.alias("checkpoint")
    manifest = checkpoint.c.metadata["replacement_manifest"]
    after = ""
    while True:
        rows = conn.execute(
            sa.select(
                _states.c.chat_id,
                sa.or_(
                    # Mid-turn summaries always covered the answer in progress until they began to
                    # record how far into it they reach.
                    sa.and_(
                        manifest["phase"].as_string() == "mid_turn",
                        manifest["covered_answer"]["message_id"].as_string().is_(None),
                    ),
                    _answer_finished_later(checkpoint, _states.c.covered_seq),
                    _history_lost(checkpoint),
                ).label("broken"),
            )
            .select_from(
                _states.join(checkpoint, checkpoint.c.message_id == _states.c.active_checkpoint_id)
            )
            .where(_states.c.chat_id > after)
            .order_by(_states.c.chat_id)
            .limit(_BATCH)
        ).all()
        if not rows:
            return changed
        broken = [row.chat_id for row in rows if row.broken]
        if broken:
            changed += _reset(conn, _states.c.chat_id.in_(broken))
        after = rows[-1].chat_id


def restore_tool_previews(conn: sa.engine.Connection) -> int:
    """Derive the previews that are missing from the full tool results."""
    with Session(bind=conn) as db:
        return backfill_display(db, batch_size=50)


def backfill_display(db: Session, *, batch_size: int = 10) -> int:
    """Resumable backfill in committed batches; use a dedicated session."""
    total, after = 0, ""
    while True:
        rows = (
            db.query(ChatMessage.message_id, ChatMessage.tool_calls)
            .filter(
                ChatMessage.message_id > after,
                ChatMessage.tool_calls_display.is_(None),
                ChatMessage.tool_calls.is_not(None),
            )
            .order_by(ChatMessage.message_id)
            .limit(batch_size)
            .all()
        )
        if not rows:
            return total
        for message_id, raw in rows:
            if raw is not None:
                # Compare-and-set: a concurrent writer cannot publish an old preview.
                total += db.execute(
                    sa.update(ChatMessage)
                    .where(
                        ChatMessage.message_id == message_id,
                        ChatMessage.tool_calls_display.is_(None),
                        ChatMessage.tool_calls == raw,
                    )
                    .values(tool_calls_display=tool_calls_for_history(raw))
                ).rowcount
        after = rows[-1].message_id
        db.commit()


def keep_one_feedback_per_user(conn: sa.engine.Connection) -> int:
    """Delete all but the latest evaluation a user gave the same answer, then enforce it."""
    order = (_feedback.c.updated_at.desc().nulls_last(), _feedback.c.feedback_id.desc())
    ranked = (
        sa.select(
            _feedback.c.feedback_id,
            sa.func.row_number()
            .over(partition_by=(_feedback.c.message_id, _feedback.c.user_id), order_by=order)
            .label("position"),
        )
        .where(_feedback.c.user_id.is_not(None))
        .subquery()
    )
    removed = conn.execute(
        sa.delete(_feedback).where(
            _feedback.c.feedback_id.in_(
                sa.select(ranked.c.feedback_id).where(ranked.c.position > 1)
            )
        )
    ).rowcount
    if conn.dialect.name == "postgresql":
        # An interrupted concurrent build leaves an invalid index under the same name.
        if is_invalid(conn, _FEEDBACK_INDEX):
            with without_lock_timeout(conn):
                conn.execute(sa.text(f"DROP INDEX CONCURRENTLY {_FEEDBACK_INDEX}"))
        build = "CREATE UNIQUE INDEX CONCURRENTLY"
    else:
        build = "CREATE UNIQUE INDEX"
    with without_lock_timeout(conn):
        conn.execute(
            sa.text(
                f"{build} IF NOT EXISTS {_FEEDBACK_INDEX} ON message_feedback (message_id, user_id)"
            )
        )
    return removed


def repair_chat_state(conn: sa.engine.Connection) -> None:
    """Everything above; ``conn`` commits each statement (autocommit)."""
    keep_one_feedback_per_user(conn)
    repair_compaction_states(conn)
    restore_tool_previews(conn)
