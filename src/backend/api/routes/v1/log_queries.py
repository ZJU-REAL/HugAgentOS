"""Query and serialization helpers shared by the call-log routes.

Used by both the personal logs (``me_logs.py``, present in every edition) and the
EE admin console logs (``admin_logs.py``), so it must not live in an ``admin_*``
module: those are dropped from the CE tree.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional

from core.foundation.db.models import ChatSession, SkillCallLog, SubAgentCallLog, ToolCallLog
from core.foundation.infra.responses import paginated_response
from core.models.labels import load_model_labels
from fastapi import HTTPException
from sqlalchemy import desc
from sqlalchemy.orm import Session

_DATETIME_FIELDS = ("started_at", "completed_at", "created_at")


def row_to_dict(row: Any, *, session_title: Optional[str] = None) -> Dict[str, Any]:
    """Convert a SQLAlchemy row to a JSON-serializable dict with ISO datetimes."""
    data: Dict[str, Any] = {}
    for col in row.__table__.columns:
        val = getattr(row, col.name)
        if col.name in _DATETIME_FIELDS and val is not None:
            val = val.isoformat()
        data[col.name] = val
    if session_title is not None or "chat_id" in data:
        data["session_title"] = session_title
    return data


def session_title_map(db: Session, chat_ids: List[str]) -> Dict[str, str]:
    if not chat_ids:
        return {}
    rows = (
        db.query(ChatSession.chat_id, ChatSession.title)
        .filter(ChatSession.chat_id.in_(list(set(chat_ids))))
        .all()
    )
    return {r.chat_id: r.title for r in rows}


def serialize_log(row, titles: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    title = (titles or {}).get(getattr(row, "chat_id", None))
    return row_to_dict(row, session_title=title)


def label_models(db: Session, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Show the display name on call logs that record a model."""
    named = [item for item in items if item.get("model")]
    if named:
        labels = load_model_labels(db)
        for item in named:
            item["model"] = labels.label(item["model"])
    return items


def apply_filters(query, mapping: Dict[Any, Any]):
    """Apply each (column → value) pair as an equality filter, skipping ``None`` entries."""
    for col, value in mapping.items():
        if value is not None:
            query = query.filter(col == value)
    return query


def apply_date_range(query, col, date_from, date_to):
    if date_from:
        query = query.filter(col >= date_from)
    if date_to:
        query = query.filter(col <= date_to)
    return query


def paginate_ordered(query, page: int, page_size: int, order_col):
    total = query.count()
    rows = (
        query.order_by(desc(order_col))
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return rows, total


def collect_subagent_subtree_ids(
    db: Session, root_id: str, *, user_id: Optional[str] = None
) -> List[str]:
    """BFS over parent_subagent_log_id (actual depth ≤ 2, no CTE needed)."""
    all_ids = [root_id]
    frontier = [root_id]
    while frontier:
        q = db.query(SubAgentCallLog.id).filter(
            SubAgentCallLog.parent_subagent_log_id.in_(frontier)
        )
        q = apply_filters(q, {SubAgentCallLog.user_id: user_id})
        next_ids = [r.id for r in q.all()]
        if not next_ids:
            break
        all_ids.extend(next_ids)
        frontier = next_ids
    return all_ids


def build_subagent_detail(
    db: Session, row: SubAgentCallLog, *, user_id: Optional[str] = None
) -> Dict[str, Any]:
    """Build detail payload for a sub-agent log including child steps and descendant tool/skill calls."""
    titles = session_title_map(db, [row.chat_id] if row.chat_id else [])
    detail = serialize_log(row, titles)

    steps_q = db.query(SubAgentCallLog).filter(SubAgentCallLog.parent_subagent_log_id == row.id)
    steps_q = apply_filters(steps_q, {SubAgentCallLog.user_id: user_id})
    detail["child_steps"] = [
        serialize_log(s) for s in steps_q.order_by(SubAgentCallLog.step_index).all()
    ]

    subtree_ids = collect_subagent_subtree_ids(db, row.id, user_id=user_id)
    for key, model in (("tool_calls", ToolCallLog), ("skill_calls", SkillCallLog)):
        q = db.query(model).filter(model.subagent_log_id.in_(subtree_ids))
        q = apply_filters(q, {model.user_id: user_id})
        detail[key] = [serialize_log(item) for item in q.order_by(model.created_at).all()]
    label_models(db, [detail, *detail["child_steps"]])
    return detail


def list_scoped_call_logs(
    db: Session,
    model,
    filters: Dict[Any, Any],
    *,
    date_from: Optional[datetime],
    date_to: Optional[datetime],
    page: int,
    page_size: int,
    only_root_parents: bool = False,
):
    query = apply_filters(db.query(model), filters)
    if only_root_parents:
        query = query.filter(model.parent_subagent_log_id.is_(None))
    query = apply_date_range(query, model.created_at, date_from, date_to)
    rows, total = paginate_ordered(query, page, page_size, model.created_at)
    titles = session_title_map(db, [r.chat_id for r in rows if r.chat_id])
    return paginated_response(
        items=label_models(db, [serialize_log(r, titles) for r in rows]),
        page=page,
        page_size=page_size,
        total_items=total,
    )


def get_own_log_row(db: Session, model, log_id: str, user_id: str):
    """Fetch a single row by id and verify ownership — other users' logs always 404."""
    row = db.query(model).filter(model.id == log_id).one_or_none()
    if row is None or row.user_id != user_id:
        raise HTTPException(status_code=404, detail="Log not found")
    return row
