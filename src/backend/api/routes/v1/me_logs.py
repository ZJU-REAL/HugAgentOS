"""Personal call-log API (/v1/me/logs) — queries the user's own data only."""

from __future__ import annotations

from datetime import datetime
from typing import Dict, Optional

from api.routes.v1.log_queries import (
    apply_date_range as _apply_date_range,
    build_subagent_detail,
    get_own_log_row,
    list_scoped_call_logs,
    paginate_ordered,
    serialize_log as _serialize,
    session_title_map as _session_title_map,
)
from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.db.engine import get_db
from core.foundation.db.models import ChatMessage, ChatSession, SkillCallLog, SubAgentCallLog, ToolCallLog
from core.foundation.db.statistics import model_usage_message_filter
from core.foundation.infra.responses import paginated_response, success_response
from core.models.labels import load_model_labels
from fastapi import APIRouter, Depends, Query
from sqlalchemy import Integer, cast, func
from sqlalchemy.orm import Session

router = APIRouter(prefix="/v1/me/logs", tags=["My Logs"])


def _get_my_log_detail(db: Session, model, log_id: str, user_id: str):
    row = get_own_log_row(db, model, log_id, user_id)
    titles = _session_title_map(db, [row.chat_id] if row.chat_id else [])
    return success_response(data=_serialize(row, titles))


@router.get("/tools", summary="我的工具调用日志")
def list_my_tool_logs(
    chat_id: Optional[str] = Query(None),
    tool_name: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    source: Optional[str] = Query(None),
    date_from: Optional[datetime] = Query(None),
    date_to: Optional[datetime] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """分页查询本人的工具调用日志，支持按会话/工具名/状态/来源/时间过滤。"""
    return list_scoped_call_logs(
        db,
        ToolCallLog,
        {
            ToolCallLog.user_id: user.user_id,
            ToolCallLog.chat_id: chat_id,
            ToolCallLog.tool_name: tool_name,
            ToolCallLog.status: status,
            ToolCallLog.source: source,
        },
        date_from=date_from,
        date_to=date_to,
        page=page,
        page_size=page_size,
    )


@router.get("/tools/{log_id}", summary="我的工具调用日志详情")
def get_my_tool_log(
    log_id: str,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """按日志 ID 获取本人单条工具调用记录；他人日志返回 404。"""
    return _get_my_log_detail(db, ToolCallLog, log_id, user.user_id)


@router.get("/skills", summary="我的技能调用日志")
def list_my_skill_logs(
    chat_id: Optional[str] = Query(None),
    skill_name: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    date_from: Optional[datetime] = Query(None),
    date_to: Optional[datetime] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """分页查询本人的技能调用日志，支持按会话/技能名/状态/时间过滤。"""
    return list_scoped_call_logs(
        db,
        SkillCallLog,
        {
            SkillCallLog.user_id: user.user_id,
            SkillCallLog.chat_id: chat_id,
            SkillCallLog.skill_name: skill_name,
            SkillCallLog.status: status,
        },
        date_from=date_from,
        date_to=date_to,
        page=page,
        page_size=page_size,
    )


@router.get("/skills/{log_id}", summary="我的技能调用日志详情")
def get_my_skill_log(
    log_id: str,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """按日志 ID 获取本人单条技能调用记录；他人日志返回 404。"""
    return _get_my_log_detail(db, SkillCallLog, log_id, user.user_id)


@router.get("/subagents", summary="我的子智能体调用日志")
def list_my_subagent_logs(
    chat_id: Optional[str] = Query(None),
    subagent_name: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    only_parents: bool = Query(True),
    date_from: Optional[datetime] = Query(None),
    date_to: Optional[datetime] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """分页查询本人的子智能体调用日志；only_parents（默认开）仅取顶层节点。"""
    return list_scoped_call_logs(
        db,
        SubAgentCallLog,
        {
            SubAgentCallLog.user_id: user.user_id,
            SubAgentCallLog.chat_id: chat_id,
            SubAgentCallLog.subagent_name: subagent_name,
            SubAgentCallLog.status: status,
        },
        date_from=date_from,
        date_to=date_to,
        page=page,
        page_size=page_size,
        only_root_parents=only_parents,
    )


@router.get("/subagents/{log_id}", summary="我的子智能体调用日志详情")
def get_my_subagent_log(
    log_id: str,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """获取本人单条子智能体日志详情，含子步骤与整棵子树下的工具/技能调用。"""
    row = get_own_log_row(db, SubAgentCallLog, log_id, user.user_id)
    return success_response(data=build_subagent_detail(db, row, user_id=user.user_id))


def _token_sum(field: str):
    return func.coalesce(func.sum(cast(ChatMessage.usage[field].as_string(), Integer)), 0)


def _my_model_usage(
    query, user_id: str, date_from: Optional[datetime], date_to: Optional[datetime]
):
    query = (
        query.join(ChatSession, ChatMessage.chat_id == ChatSession.chat_id)
        .filter(ChatSession.user_id == user_id)
        .filter(model_usage_message_filter())
    )
    return _apply_date_range(query, ChatMessage.created_at, date_from, date_to)


@router.get("/usage", summary="我的模型用量明细")
def list_my_usage(
    date_from: Optional[datetime] = Query(None),
    date_to: Optional[datetime] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """分页列出本人每次请求的模型用量（Token 明细），按时间倒序。"""
    query = db.query(
        ChatMessage.message_id,
        ChatMessage.chat_id,
        load_model_labels(db).message_label().label("model"),
        ChatMessage.usage,
        ChatMessage.error,
        ChatMessage.created_at,
        ChatSession.title.label("session_title"),
    )
    query = _my_model_usage(query, user.user_id, date_from, date_to)
    rows, total = paginate_ordered(query, page, page_size, ChatMessage.created_at)
    items = []
    for r in rows:
        usage = r.usage or {}
        pt = usage.get("prompt_tokens", 0) or 0
        ct = usage.get("completion_tokens", 0) or 0
        items.append(
            {
                "message_id": r.message_id,
                "chat_id": r.chat_id,
                "session_title": r.session_title,
                "model": r.model,
                "prompt_tokens": pt,
                "completion_tokens": ct,
                "total_tokens": pt + ct,
                "has_error": r.error is not None,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
        )
    return paginated_response(items=items, page=page, page_size=page_size, total_items=total)


@router.get("/usage/summary", summary="我的模型用量汇总")
def my_usage_summary(
    date_from: Optional[datetime] = Query(None),
    date_to: Optional[datetime] = Query(None),
    group_by: str = Query("day", pattern="^(day|model)$"),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """按天或模型聚合本人的请求数与 Token 用量。"""
    group_col = func.date(ChatMessage.created_at) if group_by == "day" else load_model_labels(db).message_label()
    query = db.query(
        group_col.label("group_key"),
        func.count().label("requests"),
        _token_sum("prompt_tokens"),
        _token_sum("completion_tokens"),
    )
    query = _my_model_usage(query, user.user_id, date_from, date_to).group_by("group_key")

    # A missing and an empty model name are two groups in SQL and one "unknown" here.
    buckets: Dict[str, Dict[str, int]] = {}
    for group_key, requests, prompt_tokens, completion_tokens in query.all():
        key = str(group_key) if group_key else "unknown"
        bucket = buckets.setdefault(
            key, {"total_requests": 0, "prompt_tokens": 0, "completion_tokens": 0}
        )
        bucket["total_requests"] += requests
        bucket["prompt_tokens"] += int(prompt_tokens)
        bucket["completion_tokens"] += int(completion_tokens)

    items = [
        {
            "group_key": key,
            **b,
            "total_tokens": b["prompt_tokens"] + b["completion_tokens"],
        }
        for key, b in sorted(buckets.items())
    ]
    return success_response(data=items)
