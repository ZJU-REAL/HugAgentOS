"""Add, upsert and delete chat messages."""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from core.agent.context.model_steps import replace_final_text
from core.chat.messages import limits
from core.foundation.db.models import ChatMessage, ChatSession
from core.foundation.db.repository.chat import strip_nul
from core.foundation.infra.time import utc_now
from sqlalchemy import func
from sqlalchemy.orm import defer


def _clamp_extra(thinking: Optional[List[Dict[str, Any]]], extra: Optional[Dict[str, Any]]):
    kept_thinking, kept_segments = limits.clamp_thinking(thinking, (extra or {}).get("segments"))
    if extra is not None and "segments" in extra:
        extra["segments"] = kept_segments
    return kept_thinking, extra


def _touch_session(self, chat_id: str, *, inc_count: bool = False, commit: bool = True) -> None:
    now = utc_now()
    changed = {ChatSession.updated_at: now, ChatSession.last_message_at: now}
    if inc_count:
        changed[ChatSession.message_count] = func.coalesce(ChatSession.message_count, 0) + 1
    self.db.query(ChatSession).filter(
        ChatSession.chat_id == chat_id, ChatSession.deleted_at.is_(None)
    ).update(changed)
    if commit:
        self.db.commit()


def add_message(
    self,
    chat_id: str,
    role: str,
    content: str,
    model: Optional[str] = None,
    thinking: Optional[List[Dict[str, Any]]] = None,
    tool_calls: Optional[List[Dict]] = None,
    usage: Optional[Dict] = None,
    error: Optional[Dict] = None,
    extra_data: Dict = None,
    message_id: Optional[str] = None,
    commit: bool = True,
    chat_seq: Optional[int] = None,
    model_steps: Optional[List[Dict[str, Any]]] = None,
) -> ChatMessage:
    """Add a message to a chat session."""
    kept_thinking, extra = _clamp_extra(thinking, dict(extra_data or {}))
    message = self.message_repo.create(
        {
            "message_id": message_id or f"msg_{uuid.uuid4().hex[:16]}",
            "chat_id": chat_id,
            "chat_seq": chat_seq,
            "role": role,
            "content": limits.clamp_message_content(content),
            "model": model,
            "thinking": kept_thinking,
            "tool_calls": tool_calls,
            "model_steps": model_steps,
            "usage": usage,
            "error": error,
            "extra_data": extra,
        },
        commit=commit,
    )
    _touch_session(self, chat_id, inc_count=True, commit=commit)
    return message


def upsert_message(
    self,
    chat_id: str,
    role: str,
    content: str,
    *,
    message_id: str,
    model: Optional[str] = None,
    thinking: Optional[List[Dict[str, Any]]] = None,
    tool_calls: Optional[List[Dict]] = None,
    usage: Optional[Dict] = None,
    error: Optional[Dict] = None,
    extra_data: Dict = None,
    commit: bool = True,
    chat_seq: Optional[int] = None,
    model_steps: Optional[List[Dict[str, Any]]] = None,
) -> ChatMessage:
    """Idempotently upsert a message by message_id: overwrite in place if it exists, otherwise create."""
    # The stored JSON is replaced, never read: on a turn with many tool results decoding it
    # costs as much as the write itself.
    existing = (
        self.db.query(ChatMessage)
        .options(
            defer(ChatMessage.thinking),
            defer(ChatMessage.tool_calls),
            defer(ChatMessage.model_steps),
        )
        .filter(ChatMessage.message_id == message_id)
        .first()
    )
    if existing is None:
        return self.add_message(
            chat_id=chat_id,
            role=role,
            content=content,
            model=model,
            thinking=thinking,
            tool_calls=tool_calls,
            usage=usage,
            error=error,
            extra_data=extra_data,
            message_id=message_id,
            commit=commit,
            chat_seq=chat_seq,
            model_steps=model_steps,
        )
    kept_thinking, extra = _clamp_extra(
        thinking, dict(extra_data) if extra_data is not None else None
    )
    patch: Dict[str, Any] = {"content": limits.clamp_message_content(content)}
    for k, v in (
        ("model", model),
        ("thinking", kept_thinking if thinking is not None else None),
        ("tool_calls", tool_calls),
        ("model_steps", model_steps),
        ("usage", usage),
        ("error", error),
        ("extra_data", extra),
    ):
        if v is not None:
            patch[k] = v
    for key, value in patch.items():
        setattr(existing, key, strip_nul(value))
    if commit:
        self.db.commit()
        self.db.refresh(existing)
    else:
        self.db.flush()
    _touch_session(self, chat_id, commit=commit)
    return existing


def update_message_extra_data(self, message_id: str, patch: Dict[str, Any]) -> bool:
    """Merge *patch* into a message's extra_data. Returns True on success."""
    return self.message_repo.update_extra_data(message_id, patch) is not None
