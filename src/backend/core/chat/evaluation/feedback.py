"""User evaluation of finished tasks (assistant answers): verdicts, reasons and reminders."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional

from core.chat.constants import (
    ADOPT,
    EVALUATION_DEFAULT_ADOPT,
    EVALUATION_GATE_PENDING_KEY,
    EVALUATION_GATE_STORAGE_KEY,
    EVALUATION_NOT_NEEDED,
    EVALUATION_PENDING,
    EVALUATION_REASON_LABELS,
    EVALUATION_REASONS,
    EVALUATION_REMINDER_LIMIT,
    EVALUATION_SPOT_CHECK,
    REJECT,
    VERDICTS,
)
from core.foundation.config.store import evaluation_gate_options as gate_options
from core.foundation.db.models import ChatMessage, ChatRun, ChatSession, MessageFeedback
from core.foundation.db.reserved_chats import ordinary_chat_filter
from core.foundation.infra.time import as_utc, utc_now
from core.runs.constants import BACKGROUND_RUN_KINDS, KIND_AUTONOMOUS_LOOP
from sqlalchemy import and_, func, not_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

REMINDER_WORKING_DAYS = 3
NOT_EVALUATED_KINDS = (*BACKGROUND_RUN_KINDS, KIND_AUTONOMOUS_LOOP)


def is_evaluable(payload: Optional[Dict[str, Any]]) -> bool:
    """Whether a run (by request payload) is a user-requested task eligible for evaluation."""
    payload = payload if isinstance(payload, dict) else {}
    return (
        str(payload.get("kind") or "chat") not in NOT_EVALUATED_KINDS
        and not payload.get("automation_task_id")
        and not payload.get("loop_id")
    )


def evaluable_run_filter():
    """SQL twin of :func:`is_evaluable` on ``ChatRun``."""
    kind = func.coalesce(ChatRun.request_payload["kind"].as_string(), "chat")
    return and_(
        kind.not_in(NOT_EVALUATED_KINDS),
        ChatRun.request_payload["automation_task_id"].as_string().is_(None),
        ChatRun.request_payload["loop_id"].as_string().is_(None),
    )


def excluded_messages(db: Session, chat_id: str) -> List[str]:
    rows = db.query(ChatRun.message_id).filter(
        ChatRun.chat_id == chat_id,
        ChatRun.message_id.is_not(None),
        not_(evaluable_run_filter()),
    )
    return sorted({mid for (mid,) in rows})


def message_evaluable(db: Session, message_id: str) -> bool:
    return (
        db.query(ChatRun.run_id)
        .filter(ChatRun.message_id == message_id, not_(evaluable_run_filter()))
        .first()
        is None
    )


def legacy_rating(verdict: str) -> str:
    return "like" if verdict == ADOPT else "dislike"


def save_feedback(
    db: Session,
    *,
    message_id: str,
    chat_id: str,
    user_id: str,
    verdict: str,
    reasons: List[str],
    comment: Optional[str],
) -> MessageFeedback:
    """Store the user's one evaluation of an answer, replacing an earlier one."""
    values = {
        "rating": legacy_rating(verdict),
        "verdict": verdict,
        "reasons": reasons,
        "comment": comment,
    }

    def update() -> Optional[MessageFeedback]:
        record = (
            db.query(MessageFeedback)
            .filter(MessageFeedback.message_id == message_id, MessageFeedback.user_id == user_id)
            .first()
        )
        if record is not None:
            for key, value in {**values, "updated_at": utc_now()}.items():
                setattr(record, key, value)
            db.flush()
        return record

    record = update()
    if record is None:
        try:
            with db.begin_nested():
                record = MessageFeedback(
                    message_id=message_id, chat_id=chat_id, user_id=user_id, **values
                )
                db.add(record)
        except IntegrityError:
            record = update()  # A double click: the other request stored its row first.
            if record is None:
                raise
    db.commit()
    db.refresh(record)
    return record


def normalize_verdict(value: Optional[str]) -> Optional[str]:
    if value in VERDICTS:
        return value
    return ADOPT if value == "like" else (REJECT if value == "dislike" else None)


def effective_verdict(rating: Optional[str], verdict: Optional[str]) -> Optional[str]:
    return normalize_verdict(verdict) or normalize_verdict(rating)


def clean_reasons(values: Optional[Iterable[str]]) -> List[str]:
    picked = set(values or ())
    return [key for key in EVALUATION_REASONS if key in picked]


def stored_reasons(values: Optional[Iterable[str]]) -> List[str]:
    picked = set(values or ())
    return [key for key in EVALUATION_REASON_LABELS if key in picked]


def _local_date(value: datetime) -> date:
    return as_utc(value).astimezone().date()


def working_days_between(start: datetime, end: datetime) -> int:
    """Whole working days (Mon–Fri) after ``start``'s day up to and including ``end``'s day."""
    first, last = _local_date(start), _local_date(end)
    if last <= first:
        return 0
    weeks, rest = divmod((last - first).days, 7)
    return weeks * 5 + sum((first.weekday() + day) % 7 < 5 for day in range(1, rest + 1))


def reminder_cutoff(now: Optional[datetime] = None) -> datetime:
    """Earliest delivery time still inside the reminder window (UTC)."""
    day, counted = _local_date(now or utc_now()), 0
    while counted < REMINDER_WORKING_DAYS:
        if day.weekday() < 5:
            counted += 1
        day -= timedelta(days=1)
    return datetime.combine(day, datetime.min.time()).astimezone().astimezone(timezone.utc)


def unrated_state(
    delivered_at: Optional[datetime],
    *,
    complex_task: bool,
    now: Optional[datetime] = None,
    need_evaluation: bool = True,
) -> str:
    """Derived state of an unrated answer: not_needed, pending, default_adopt, or spot_check."""
    if not need_evaluation:
        return EVALUATION_NOT_NEEDED
    if (
        delivered_at is None
        or working_days_between(delivered_at, now or utc_now()) <= REMINDER_WORKING_DAYS
    ):
        return EVALUATION_PENDING
    return EVALUATION_SPOT_CHECK if complex_task else EVALUATION_DEFAULT_ADOPT


def feedback_to_dict(row: MessageFeedback) -> Dict[str, Any]:
    return {
        "feedback_id": row.feedback_id,
        "message_id": row.message_id,
        "verdict": effective_verdict(row.rating, row.verdict),
        "reasons": stored_reasons(row.reasons or []),
        "comment": row.comment or "",
        "updated_at": as_utc(row.updated_at).isoformat() if row.updated_at else None,
    }


def chat_feedback(db: Session, chat_id: str, user_id: str) -> Dict[str, Dict[str, Any]]:
    rows = db.query(MessageFeedback).filter(
        MessageFeedback.chat_id == chat_id, MessageFeedback.user_id == user_id
    )
    return {row.message_id: feedback_to_dict(row) for row in rows}


def _unrated_answers(db: Session, user_id: str, *, since: datetime, with_gate: bool) -> List[Any]:
    """The user's finished, evaluable answers without a rating, newest first."""
    delivered = func.coalesce(ChatRun.completed_at, ChatRun.updated_at)
    columns = [
        ChatRun.chat_id,
        ChatRun.message_id,
        delivered.label("delivered_at"),
        ChatSession.title,
    ]
    if with_gate:
        columns += [
            ChatMessage.extra_data[EVALUATION_GATE_STORAGE_KEY].label("gate"),
            ChatMessage.extra_data[EVALUATION_GATE_PENDING_KEY].label("gate_pending"),
        ]
    return db.execute(
        select(*columns)
        .join(ChatSession, ChatSession.chat_id == ChatRun.chat_id)
        .join(ChatMessage, ChatMessage.message_id == ChatRun.message_id)
        .outerjoin(
            MessageFeedback,
            and_(
                MessageFeedback.message_id == ChatRun.message_id, MessageFeedback.user_id == user_id
            ),
        )
        .where(
            ChatRun.user_id == user_id,
            ChatSession.user_id == user_id,
            ChatSession.deleted_at.is_(None),
            ChatSession.channel_id.is_(None),
            ordinary_chat_filter(ChatRun.chat_id),
            evaluable_run_filter(),
            ChatRun.status == "completed",
            ChatRun.message_id.is_not(None),
            ChatRun.updated_at >= since,
            delivered >= since,
            MessageFeedback.feedback_id.is_(None),
        )
        .order_by(delivered.desc(), ChatRun.run_id.desc())
    ).all()


def pending_evaluations(
    db: Session,
    user_id: str,
    *,
    limit: int = EVALUATION_REMINDER_LIMIT,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Unrated answers of the user's own chats still inside the reminder window."""
    # The gate reads this module's rating rules, so it is only reachable from here at run time.
    from core.chat.evaluation import gate as evaluation_gate

    gate = gate_options.evaluation_gate_options()
    gating_start = evaluation_gate.gating_window_start(gate.timeout_ms, now)
    seen_messages: set[str] = set()
    per_chat: Dict[str, Dict[str, Any]] = {}
    total = 0
    for row in _unrated_answers(db, user_id, since=reminder_cutoff(now), with_gate=gate.enabled):
        if row.message_id in seen_messages:
            continue
        seen_messages.add(row.message_id)
        if gate.enabled:
            state = evaluation_gate.gate_state(row.gate, row.gate_pending)
            if state.not_needed or state.gating("completed", row.delivered_at, gating_start):
                continue
        total += 1
        if (entry := per_chat.get(row.chat_id)) is None:
            per_chat[row.chat_id] = {
                "chat_id": row.chat_id,
                "title": row.title or "",
                "message_id": row.message_id,
                "delivered_at": as_utc(row.delivered_at).isoformat() if row.delivered_at else None,
                "unrated": 1,
            }
        else:
            entry["unrated"] += 1
    ordered = list(per_chat.values())
    return {
        "items": ordered[:limit],
        "chat_ids": [i["chat_id"] for i in ordered],
        "total": total,
        "gate_enabled": gate.enabled,
    }
