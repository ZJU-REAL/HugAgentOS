"""Reconstruct Episodes from historical logs, joined on the assistant ``message_id``.

Backfilled Episodes carry no asset snapshot, because what the run was pinned to was
never recorded. They are marked ``backfilled`` and refused by counterfactual replay,
whose premise is "everything else held fixed", but stay usable for pattern
discovery and rule calibration.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Set

from core.evolution.evidence.events import TraceSink
from core.evolution.evidence.trace_assembler import (
    assemble_episode,
    emit_tool_events,
    tool_rows_for,
)
from core.evolution.prefs import resolve_for_user
from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import ChatMessage, ChatSession
from core.foundation.db.models.evolution import EvolutionEpisode
from core.foundation.db.statistics import model_usage_message_filter

logger = logging.getLogger(__name__)

# Bounded so a backfill of a large history cannot monopolise the database.
DEFAULT_BATCH_SIZE = 200


def _candidate_messages(db, *, since: datetime, until: datetime, limit: int) -> List[tuple]:
    """Assistant messages in the window that have no Episode yet."""

    existing = db.query(EvolutionEpisode.message_id).subquery()
    return (
        db.query(
            ChatMessage.message_id,
            ChatMessage.chat_id,
            ChatMessage.created_at,
            ChatMessage.chat_seq,
        )
        .filter(
            model_usage_message_filter(),
            ChatMessage.created_at >= since,
            ChatMessage.created_at < until,
            ~ChatMessage.message_id.in_(db.query(existing.c.message_id)),
        )
        .order_by(ChatMessage.created_at.asc(), ChatMessage.chat_seq.asc())
        .limit(limit)
        .all()
    )


def _objective_for(db, chat_id: str, before_seq: int) -> str:
    """The user turn that prompted this answer, used as the objective."""

    row = (
        db.query(ChatMessage.content)
        .filter(
            ChatMessage.chat_id == chat_id,
            ChatMessage.role == "user",
            ChatMessage.chat_seq <= before_seq,
        )
        .order_by(ChatMessage.chat_seq.desc())
        .first()
    )
    return (row[0] if row else "") or ""


def _users_for(db, chat_ids: Set[str]) -> Dict[str, str]:
    return dict(
        db.query(ChatSession.chat_id, ChatSession.user_id)
        .filter(ChatSession.chat_id.in_(chat_ids))
        .all()
    )


def _outcome_from_logs(db, message_id: str, rows: Sequence[Any]) -> Optional[Dict[str, object]]:
    """Derive a verdict for a historical run from what was actually recorded (``rows``: its tool calls).

    Without a verdict every backfilled Episode reads as ``unknown``, and both mining
    paths require ``success``, so it could never support a candidate. The signal is
    deliberately narrow and labelled weak:

    * any tool call that did not succeed → ``failed``;
    * at least one tool call, all successful, and the answer itself carries no
      error → ``success``, at a quality score that clears the mining threshold
      without pretending to be a graded judgement;
    * no tool calls → no verdict at all: inventing "success" would inflate every
      rate the console reports.

    It is a proxy, not ground truth; ``verdict_source`` lets a reviewer tell it
    apart from an explicit user judgement.
    """

    if not rows:
        return None

    failed = [r for r in rows if str(r.status or "success") != "success"]
    message = (
        db.query(ChatMessage.content, ChatMessage.error)
        .filter(ChatMessage.message_id == message_id)
        .first()
    )
    answered = bool(message is not None and (message.content or "").strip())
    message_errored = bool(message is not None and message.error)

    if failed or message_errored or not answered:
        return {
            "verdict": "failed",
            "verdict_source": "backfill_tool_status",
            "signals": ["tool_status"],
            "weak": True,
            "failed_tool_calls": len(failed),
        }
    return {
        "verdict": "success",
        "verdict_source": "backfill_tool_status",
        "signals": ["tool_status"],
        "weak": True,
        "quality_score": 0.7,
        "tool_calls": len(rows),
    }


def _backfill_message(message: Any, *, user_id: str, privacy_class: str) -> bool:
    """Reconstruct one answer's Episode; whether it was created."""
    message_id, chat_id = message.message_id, message.chat_id or ""
    # Read, then write: no session stays open around the ones the writers use.
    with SessionLocal() as db:
        objective = _objective_for(db, chat_id, message.chat_seq)
        calls = tool_rows_for(db, message_id, chat_id)
        outcome = _outcome_from_logs(db, message_id, calls)

    # Historical runs have tool logs but no trace events;
    # bridge them so the backfill is actually usable for mining.
    sink = TraceSink(message_id=message_id, chat_id=chat_id, user_id=user_id)
    emit_tool_events(sink, rows=calls)
    episode_id = assemble_episode(
        sink,
        objective=objective,
        outcome=outcome,
        completed_at=message.created_at,
        privacy_class=privacy_class,
        backfilled=True,
    )
    return episode_id is not None


def backfill_episodes(
    *,
    days: int = 30,
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_batches: Optional[int] = None,
    max_seconds: Optional[float] = None,
) -> Dict[str, Any]:
    """Reconstruct Episodes for assistant messages that do not have one.

    Idempotent: messages that already have an Episode are filtered out by the query,
    so a re-run after an interruption simply resumes. ``complete`` is false when a cap or an
    error stopped it with messages left.

    An Episode takes the privacy class its user's setting implies now: whoever has not agreed to
    take part stays out of cross-user mining here just as in a live run.
    """

    deadline = None if max_seconds is None else time.monotonic() + max_seconds
    privacy: Dict[str, str] = {}
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=days)

    stats: Dict[str, Any] = {
        "scanned": 0,
        "created": 0,
        "skipped": 0,
        "batches": 0,
        "complete": False,
    }

    while True:
        if max_batches is not None and stats["batches"] >= max_batches:
            logger.info("[backfill] batch cap reached, stopping early")
            break

        try:
            with SessionLocal() as db:
                rows = _candidate_messages(db, since=start, until=end, limit=batch_size)
                users = _users_for(db, {row.chat_id for row in rows}) if rows else {}
            if not rows:
                stats["complete"] = True
                break
            created_before = stats["created"]

            for row in rows:
                if deadline is not None and time.monotonic() >= deadline:
                    logger.info("[backfill] time cap reached, stopping early")
                    return stats
                stats["scanned"] += 1
                user_id = users.get(row.chat_id) or ""
                if user_id not in privacy:
                    privacy[user_id] = resolve_for_user(user_id)["privacy_class"]
                created = _backfill_message(row, user_id=user_id, privacy_class=privacy[user_id])
                stats["created" if created else "skipped"] += 1
        except Exception as exc:
            logger.warning("[backfill] batch failed, stopping: %s", exc)
            break

        stats["batches"] += 1
        # The filter excludes already-created episodes, so the next query advances; a batch that
        # created nothing would only be selected again.
        if stats["created"] == created_before:
            break

    logger.info(
        "[backfill] done: scanned=%(scanned)d created=%(created)d skipped=%(skipped)d",
        stats,
    )
    return stats
