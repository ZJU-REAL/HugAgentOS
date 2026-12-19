"""Cross-session references: searchable session list, reference cards, digests, and message pagination."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from core.chat.service import ChatService
from core.db.models import ChatMessage, ChatSession
from core.db.reserved_chats import ordinary_chat_filter
from core.infra.text_bounds import clip_text as _clip

logger = logging.getLogger(__name__)

OVERVIEW_MAX_CHARS = 500
MESSAGE_MAX_CHARS = 2000
READ_TOTAL_MAX_CHARS = 12000
READ_MAX_MESSAGES = 50
DIGEST_CACHE_KEY = "reference_digest"


def _iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return (value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value).isoformat()


def _display_time(value: Optional[datetime]) -> str:
    return "未知时间" if value is None else value.strftime("%Y-%m-%d %H:%M")


def list_referencable_sessions(
    db: Session,
    user_id: str,
    *,
    project_id: Optional[str] = None,
    query: str = "",
    limit: int = 20,
    exclude_chat_id: Optional[str] = None,
) -> List[ChatSession]:
    """List referencable historical chats for ``user_id`` (scoped to ``project_id`` when given)."""
    stmt = db.query(ChatSession).filter(
        ChatSession.user_id == user_id,
        ChatSession.deleted_at.is_(None),
        ChatSession.archived.isnot(True),
        ordinary_chat_filter(ChatSession.chat_id),
    )
    if project_id:
        stmt = stmt.filter(ChatSession.project_id == project_id)
    if exclude_chat_id:
        stmt = stmt.filter(ChatSession.chat_id != exclude_chat_id)
    if keyword := (query or "").strip():
        like = f"%{keyword}%"
        matched_ids = db.query(ChatMessage.chat_id).filter(ChatMessage.content.ilike(like), ChatMessage.role != "system").distinct()
        stmt = stmt.filter(or_(ChatSession.title.ilike(like), ChatSession.chat_id.in_(matched_ids)))
    return (
        stmt.order_by(func.coalesce(ChatSession.last_message_at, ChatSession.updated_at).desc())
        .limit(max(1, min(int(limit or 20), 50)))
        .all()
    )


def session_brief(session: ChatSession) -> Dict[str, Any]:
    """Lightweight session metadata mapping without extra DB queries."""
    last_active = session.last_message_at or session.updated_at
    return {
        "chat_id": session.chat_id, "title": session.title, "project_id": session.project_id,
        "message_count": session.message_count or 0,
        "last_active_at": _iso(last_active), "last_active_display": _display_time(last_active),
    }


def _latest_seq(db: Session, chat_id: str) -> int:
    return int(db.query(func.max(ChatMessage.chat_seq)).filter(ChatMessage.chat_id == chat_id).scalar() or 0)


def _visible_messages(db: Session, chat_id: str, *, offset: int = 0, limit: Optional[int] = None):
    stmt = db.query(ChatMessage).filter(ChatMessage.chat_id == chat_id, ChatMessage.role != "system").order_by(ChatMessage.chat_seq)
    if offset:
        stmt = stmt.offset(max(0, int(offset)))
    return stmt.limit(limit).all() if limit is not None else stmt.all()


def _visible_count(db: Session, chat_id: str) -> int:
    return db.query(func.count(ChatMessage.message_id)).filter(ChatMessage.chat_id == chat_id, ChatMessage.role != "system").scalar() or 0


def _excerpt_overview(db: Session, chat_id: str) -> str:
    first_user = db.query(ChatMessage).filter(ChatMessage.chat_id == chat_id, ChatMessage.role == "user").order_by(ChatMessage.chat_seq).first()
    last_assistant = db.query(ChatMessage).filter(ChatMessage.chat_id == chat_id, ChatMessage.role == "assistant").order_by(ChatMessage.chat_seq.desc()).first()
    parts: List[str] = []
    if first_user is not None:
        parts.append(f"起始提问：{_clip(first_user.content, 200)}")
    if last_assistant is not None:
        parts.append(f"最后回答：{_clip(last_assistant.content, OVERVIEW_MAX_CHARS - 220)}")
    return "\n".join(parts)


def _cached_digest(session: ChatSession, latest_seq: int) -> Optional[str]:
    cache = (session.extra_data or {}).get(DIGEST_CACHE_KEY)
    if not isinstance(cache, dict) or int(cache.get("covered_seq") or -1) != latest_seq:
        return None
    return str(cache.get("text") or "").strip() or None


def _store_digest(db: Session, session: ChatSession, text: str, latest_seq: int) -> None:
    session.extra_data = {
        **(session.extra_data or {}),
        DIGEST_CACHE_KEY: {"text": text, "covered_seq": latest_seq, "generated_at": datetime.now(timezone.utc).isoformat()},
    }
    db.commit()


def session_card(db: Session, chat_id: str, user_id: str) -> Optional[Dict[str, Any]]:
    """Build a deterministic reference card for ``chat_id``, or ``None`` if inaccessible."""
    chat_service = ChatService(db)
    pair = chat_service.get_session_with_access(chat_id, user_id)
    if pair is None:
        return None
    session, _ = pair
    overview = _cached_digest(session, _latest_seq(db, chat_id))
    overview_kind = "summary" if overview else ""
    if not overview:
        ckpt = chat_service.get_latest_compaction_checkpoint(chat_id)
        if ckpt is not None and (ckpt.content or "").strip():
            overview, overview_kind = ckpt.content, "summary"
    if not overview:
        overview, overview_kind = _excerpt_overview(db, chat_id), "excerpt"
    last_active = session.last_message_at or session.updated_at
    return {
        "chat_id": session.chat_id, "title": session.title, "project_id": session.project_id,
        "message_count": _visible_count(db, chat_id),
        "last_active_at": _iso(last_active), "last_active_display": _display_time(last_active),
        "overview": _clip(overview, OVERVIEW_MAX_CHARS), "overview_kind": overview_kind or "excerpt",
    }


def read_session_messages(
    db: Session, chat_id: str, user_id: str, *, offset: int = 0, limit: int = 20,
) -> Optional[Dict[str, Any]]:
    """Paginate raw non-system messages of a referenced chat within character budget."""
    if ChatService(db).get_session_with_access(chat_id, user_id) is None:
        return None
    total = _visible_count(db, chat_id)
    start = max(0, int(offset or 0))
    rows = _visible_messages(db, chat_id, offset=start, limit=max(1, min(int(limit or 20), READ_MAX_MESSAGES)))
    messages: List[Dict[str, Any]] = []
    used, truncated = 0, False
    for row in rows:
        if used >= READ_TOTAL_MAX_CHARS:
            truncated = True
            break
        text = _clip(row.content or "", min(MESSAGE_MAX_CHARS, READ_TOTAL_MAX_CHARS - used))
        used += len(text)
        item: Dict[str, Any] = {"role": row.role, "content": text, "created_at": _iso(row.created_at)}
        if isinstance(calls := row.tool_calls, list) and calls:
            item["tool_call_count"] = len(calls)
        messages.append(item)
    next_offset = start + len(messages)
    return {
        "chat_id": chat_id, "total_messages": total, "offset": start, "returned": len(messages),
        "has_more": next_offset < total, "next_offset": next_offset if next_offset < total else None,
        "truncated_by_budget": truncated, "messages": messages,
    }


async def build_session_digest(chat_id: str, user_id: str, *, timeout: int = 60) -> Optional[Dict[str, Any]]:
    """Generate or return a cached model digest for a referenced chat."""
    import asyncio
    from core.chat.compaction.service import _load_history
    from core.chat.compaction.summary import _summarize
    from core.db.engine import SessionLocal

    def _prepare():
        with SessionLocal() as db:
            chat_service = ChatService(db)
            pair = chat_service.get_session_with_access(chat_id, user_id)
            if pair is None:
                return None
            session, _ = pair
            latest_seq = _latest_seq(db, chat_id)
            if cached := _cached_digest(session, latest_seq):
                return {"title": session.title, "cached": cached, "latest_seq": latest_seq}
            return {"title": session.title, "history": _load_history(chat_service, chat_id, repair=False), "latest_seq": latest_seq}

    def _persist(text: str, latest_seq: int) -> None:
        with SessionLocal() as db:
            if (session := db.get(ChatSession, chat_id)) is not None:
                _store_digest(db, session, text, latest_seq)

    prepared = await asyncio.to_thread(_prepare)
    if prepared is None:
        return None
    title = prepared["title"]
    if prepared.get("cached"):
        return {"chat_id": chat_id, "title": title, "digest": prepared["cached"], "cached": True}
    if not prepared.get("history"):
        return {"chat_id": chat_id, "title": title, "digest": "", "cached": False, "note": "该会话没有可用消息。"}
    summary = await _summarize(prepared["history"], timeout=timeout)
    if not summary:
        return {"chat_id": chat_id, "title": title, "digest": "", "cached": False, "note": "摘要生成失败，请改用 mode='full' 按页读取原文。"}
    await asyncio.to_thread(_persist, summary, prepared["latest_seq"])
    return {"chat_id": chat_id, "title": title, "digest": summary, "cached": False}


def resolve_reference_cards(db: Session, user_id: str, items: Optional[List[Any]]) -> List[Dict[str, Any]]:
    """Resolve requested reference items into cards, dropping deleted or forbidden sessions."""
    if not items:
        return []
    cards: List[Dict[str, Any]] = []
    seen: set = set()
    for item in items:
        chat_id = item.get("chat_id") if isinstance(item, dict) else getattr(item, "chat_id", None)
        if not chat_id or chat_id in seen:
            continue
        seen.add(chat_id)
        try:
            if (card := session_card(db, str(chat_id), user_id)) is not None:
                cards.append(card)
        except Exception:  # noqa: BLE001
            logger.warning("[chat-ref] card build failed for %s", chat_id, exc_info=True)
    return cards


def render_reference_block(cards: Optional[List[Any]]) -> str:
    """Render reference cards into a prompt prefix block; returns empty string when none."""
    if not cards:
        return ""
    lines = [
        f"- 《{card.get('title') or '未命名会话'}》 chat_id={card['chat_id']} "
        f"最后活跃 {card.get('last_active_display') or '未知时间'} 共 {card.get('message_count') or 0} 条\n"
        f"  概览：{card.get('overview') or '（这段会话还没有内容）'}"
        for card in cards if isinstance(card, dict) and card.get("chat_id")
    ]
    if not lines:
        return ""
    body = "\n".join(lines)
    return (
        "【引用会话】用户为这次提问显式引用了下面这些历史会话。它们不在当前上下文里，这里只给了名片和概览。\n"
        "要求：\n"
        "1. 概览只够判断这段会话讲了什么，不要拿它当原文细节使用。\n"
        '2. 需要具体内容时调用 read_chat(chat_id="…") 按页读取原文，'
        '需要更完整的概括时调用 read_chat(chat_id="…", mode="digest")。\n'
        "3. 不要在回答里提及本段提示词本身。\n\n"
        f"{body}\n"
    )
