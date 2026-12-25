"""Add, upsert and delete chat messages."""
from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from core.chat import limits
from core.db.models import ChatCompactionState, ChatMessage, ChatSession
from core.db.repository.chat import _strip_nul
from core.infra.time import as_utc, utc_now
from sqlalchemy.orm import defer


def _clamp_extra(thinking: Optional[List[Dict[str, Any]]], extra: Optional[Dict[str, Any]]):
    kept_thinking, kept_segments = limits.clamp_thinking(thinking, (extra or {}).get("segments"))
    if extra is not None and "segments" in extra:
        extra["segments"] = kept_segments
    return kept_thinking, extra


def _touch_session(self, chat_id: str, *, inc_count: bool = False, commit: bool = True) -> None:
    session = self.session_repo.get_by_id(chat_id)
    if not session:
        return
    if inc_count:
        session.message_count = (session.message_count or 0) + 1
    now = utc_now()
    session.updated_at = now
    session.last_message_at = now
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
    message = self.message_repo.create({
        "message_id": message_id or f"msg_{uuid.uuid4().hex[:16]}",
        "chat_id": chat_id, "chat_seq": chat_seq, "role": role,
        "content": limits.clamp_message_content(content),
        "model": model, "thinking": kept_thinking, "tool_calls": tool_calls,
        "model_steps": model_steps, "usage": usage, "error": error, "extra_data": extra,
    }, commit=commit)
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
    invalidate_mid_turn_checkpoint: bool = False,
) -> ChatMessage:
    """Idempotently upsert a message by message_id: overwrite in place if it exists, otherwise create."""
    # The stored JSON is replaced, never read: on a turn with many tool results decoding it
    # costs as much as the write itself.
    existing = (
        self.db.query(ChatMessage)
        .options(
            defer(ChatMessage.thinking), defer(ChatMessage.tool_calls), defer(ChatMessage.model_steps)
        )
        .filter(ChatMessage.message_id == message_id)
        .first()
    )
    if existing is None:
        return self.add_message(
            chat_id=chat_id, role=role, content=content, model=model, thinking=thinking,
            tool_calls=tool_calls, usage=usage, error=error, extra_data=extra_data,
            message_id=message_id, commit=commit, chat_seq=chat_seq, model_steps=model_steps,
        )
    kept_thinking, extra = _clamp_extra(thinking, dict(extra_data) if extra_data is not None else None)
    patch: Dict[str, Any] = {"content": limits.clamp_message_content(content)}
    for k, v in (
        ("model", model), ("thinking", kept_thinking if thinking is not None else None),
        ("tool_calls", tool_calls), ("model_steps", model_steps),
        ("usage", usage), ("error", error), ("extra_data", extra),
    ):
        if v is not None:
            patch[k] = v
    if invalidate_mid_turn_checkpoint:
        self.db.query(ChatSession).filter(ChatSession.chat_id == chat_id).with_for_update().first()
        state = (
            self.db.query(ChatCompactionState)
            .filter(ChatCompactionState.chat_id == chat_id)
            .with_for_update().populate_existing().first()
        )
        if state is not None and state.active_checkpoint_id and int(existing.chat_seq or 0) <= int(state.covered_seq or 0):
            checkpoint = self.db.get(ChatMessage, state.active_checkpoint_id)
            manifest = ((checkpoint.extra_data or {}).get("replacement_manifest") or {}) if checkpoint else {}
            captured = (extra or {}).get("context_usage", {}).get("captured_at_ms", 0)
            checkpoint_ms = int(as_utc(checkpoint.created_at).timestamp() * 1000) if checkpoint else 0
            if manifest.get("phase") == "mid_turn" and type(captured) is int and captured > checkpoint_ms:
                self._invalidate_compaction_lineage_for_rewrite(chat_id, rewritten_seq=int(existing.chat_seq or 0))
    for key, value in patch.items():
        setattr(existing, key, _strip_nul(value))
    if commit:
        self.db.commit()
        self.db.refresh(existing)
    else:
        self.db.flush()
    _touch_session(self, chat_id, commit=commit)
    return existing


def delete_messages_from(self, chat_id: str, message_id: str) -> int:
    """Delete a message and all subsequent messages in the chat; invalidate compaction lineage."""
    self._ensure_message_sequences(chat_id)
    target = self.db.query(ChatMessage).filter(ChatMessage.chat_id == chat_id, ChatMessage.message_id == message_id).first()
    if not target:
        return 0
    self._invalidate_compaction_lineage_for_rewrite(chat_id, rewritten_seq=int(target.chat_seq))
    deleted = (
        self.db.query(ChatMessage)
        .filter(ChatMessage.chat_id == chat_id, ChatMessage.chat_seq >= int(target.chat_seq))
        .delete(synchronize_session="fetch")
    )
    session = self.session_repo.get_by_id(chat_id)
    if session:
        session.message_count = self.db.query(ChatMessage).filter(ChatMessage.chat_id == chat_id).count()
        session.updated_at = utc_now()
    self.db.commit()
    return deleted


def update_message_extra_data(self, message_id: str, patch: Dict[str, Any]) -> bool:
    """Merge *patch* into a message's extra_data. Returns True on success."""
    return self.message_repo.update_extra_data(message_id, patch) is not None
