"""Reconstruct Episodes from historical logs, joined on the assistant ``message_id``.

Backfilled Episodes carry no asset snapshot, because what the run was pinned to was
never recorded. They are marked ``backfilled`` and refused by counterfactual replay,
whose premise is "everything else held fixed", but stay usable for pattern
discovery and rule calibration.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from core.db.engine import SessionLocal
from core.db.usage_filters import model_usage_message_filter
from core.evolution.evidence.trace_assembler import assemble_episode

logger = logging.getLogger(__name__)

# Bounded so a backfill of a large history cannot monopolise the database.
DEFAULT_BATCH_SIZE = 200


def _candidate_messages(db, *, since: datetime, until: datetime, limit: int) -> List[tuple]:
    """Assistant messages in the window that have no Episode yet."""
    from core.db.models import ChatMessage
    from core.db.models.evolution import EvolutionEpisode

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
    from core.db.models import ChatMessage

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


def _user_for(db, chat_id: str) -> str:
    from core.db.models import ChatSession

    row = db.query(ChatSession.user_id).filter(ChatSession.chat_id == chat_id).first()
    return (row[0] if row else "") or ""


def _outcome_from_logs(db, message_id: str, chat_id: str) -> Optional[Dict[str, object]]:
    """Derive a verdict for a historical run from what was actually recorded.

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
    from core.db.models import ChatMessage
    from core.evolution.evidence.trace_assembler import _tool_rows_for

    rows = _tool_rows_for(db, message_id, chat_id)
    if not rows:
        return None

    failed = [r for r in rows if str(r.status or "success") != "success"]
    message = db.query(ChatMessage).filter(ChatMessage.message_id == message_id).first()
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


def backfill_episodes(
    *,
    days: int = 30,
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_batches: Optional[int] = None,
) -> Dict[str, int]:
    """Reconstruct Episodes for assistant messages that do not have one.

    Idempotent: messages that already have an Episode are filtered out by the query,
    so a re-run after an interruption simply resumes.
    """
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=days)

    stats = {"scanned": 0, "created": 0, "skipped": 0, "batches": 0}

    while True:
        if max_batches is not None and stats["batches"] >= max_batches:
            logger.info("[backfill] batch cap reached, stopping early")
            break

        try:
            with SessionLocal() as db:
                rows = _candidate_messages(db, since=start, until=end, limit=batch_size)
                if not rows:
                    break

                for message_id, chat_id, created_at, chat_seq in rows:
                    stats["scanned"] += 1
                    objective = _objective_for(db, chat_id, chat_seq)
                    user_id = _user_for(db, chat_id)

                    # Historical runs have tool logs but no trace events;
                    # bridge them so the backfill is actually usable for mining.
                    from core.evolution.evidence.events import TraceSink
                    from core.evolution.evidence.trace_assembler import emit_tool_events

                    sink = TraceSink(message_id=message_id, chat_id=chat_id or "", user_id=user_id)
                    if emit_tool_events(sink, message_id, chat_id or ""):
                        sink.flush()

                    episode_id = assemble_episode(
                        message_id=message_id,
                        chat_id=chat_id or "",
                        user_id=user_id,
                        objective=objective,
                        outcome=_outcome_from_logs(db, message_id, chat_id or ""),
                        completed_at=created_at,
                        backfilled=True,
                    )
                    if episode_id:
                        stats["created"] += 1
                    else:
                        stats["skipped"] += 1
        except Exception as exc:
            logger.warning("[backfill] batch failed, stopping: %s", exc)
            break

        stats["batches"] += 1
        # The filter excludes already-created episodes, so the next query advances.
        if stats["created"] == 0 and stats["skipped"] >= len(rows):
            break

    logger.info(
        "[backfill] done: scanned=%(scanned)d created=%(created)d skipped=%(skipped)d",
        stats,
    )
    return stats
