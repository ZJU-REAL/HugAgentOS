"""Data access layer — chat repositories."""

from typing import Any, Dict, List, Optional

import sqlalchemy as sa
from core.foundation.db import engine as db_engine
from core.foundation.db.models import ChatMessage, ChatSession
from core.foundation.db.json_merge import merge_json
from core.foundation.db.models.chat import reserve_chat_message_sequences
from core.foundation.db.repository._crud import create_record, update_record
from core.foundation.db.repository.chat_search import search_sessions
from core.foundation.db.repository.history_page import display_query
from core.foundation.db.reserved_chats import ordinary_chat_filter, reserved_chat_error, reserved_chat_owner
from core.foundation.infra.time import utc_now
from sqlalchemy import desc, func, or_
from sqlalchemy.orm import Session


def strip_nul(value: Any) -> Any:
    """Recursively strip NUL bytes (PostgreSQL text/JSONB rejects \\u0000)."""
    if isinstance(value, str):
        return value.replace("\x00", "") if "\x00" in value else value
    if isinstance(value, list):
        return [strip_nul(v) for v in value]
    if isinstance(value, tuple):
        return tuple(strip_nul(v) for v in value)
    if isinstance(value, dict):
        return {strip_nul(k): strip_nul(v) for k, v in value.items()}
    return value



def read_chat_extra_data(chat_id: str) -> Dict[str, Any]:
    """A copy of the chat's ``ChatSession.extra_data`` in a session of its own
    (blocking; ``{}`` when the chat or the value is absent)."""
    with db_engine.SessionLocal() as db:
        row = db.query(ChatSession.extra_data).filter(ChatSession.chat_id == chat_id).first()
    return dict((row[0] if row else None) or {})


class ChatSessionRepository:
    """Repository for chat session operations."""

    def __init__(self, db: Session):
        self.db = db

    def get_by_id(self, chat_id: str) -> Optional[ChatSession]:
        return self.db.query(ChatSession).filter(ChatSession.chat_id == chat_id, ChatSession.deleted_at.is_(None)).first()

    def list_by_user(
        self, user_id: str, page: int = 1, page_size: int = 20,
        pinned_only: bool = False, favorite_only: bool = False, exclude_automation: bool = False,
    ) -> tuple[List[ChatSession], int]:
        query = self.db.query(ChatSession).filter(
            ChatSession.user_id == user_id,
            ChatSession.deleted_at.is_(None),
            ordinary_chat_filter(ChatSession.chat_id),
        )
        if pinned_only:
            query = query.filter(ChatSession.pinned == True)  # noqa: E712
        if favorite_only:
            query = query.filter(ChatSession.favorite == True)  # noqa: E712
        if exclude_automation:
            query = query.filter(or_(
                ChatSession.extra_data.is_(None),
                ~func.cast(ChatSession.extra_data, sa.Text).contains('"automation_run"'),
            ))
        total = query.count()
        sessions = query.order_by(desc(ChatSession.updated_at)).offset((page - 1) * page_size).limit(page_size).all()
        return sessions, total

    def create(self, session_data: Dict[str, Any]) -> ChatSession:
        now = utc_now()
        return create_record(self.db, ChatSession, {**session_data, "created_at": now, "updated_at": now})

    def update(self, chat_id: str, update_data: Dict[str, Any]) -> Optional[ChatSession]:
        """Set columns; ``extra_data`` is merged key by key into the stored metadata."""
        session = self.get_by_id(chat_id)
        if reserved_chat_owner(chat_id):
            raise ValueError(reserved_chat_error(chat_id))
        if session is None:
            return None
        columns = dict(update_data)
        merge_json(self.db, ChatSession.extra_data, ChatSession.chat_id == chat_id, columns.pop("extra_data", None) or {})
        return update_record(self.db, session, columns)

    def soft_delete(self, chat_id: str) -> bool:
        session = self.get_by_id(chat_id)
        if reserved_chat_owner(chat_id):
            raise ValueError(reserved_chat_error(chat_id))
        if not session:
            return False
        now = utc_now()
        session.deleted_at = now
        self.db.query(ChatSession).filter(
            ChatSession.parent_chat_id == chat_id, ChatSession.deleted_at.is_(None)
        ).update({ChatSession.deleted_at: now}, synchronize_session=False)
        self.db.commit()
        return True

    def search(
        self, user_id: str, query: str, page: int = 1, page_size: int = 20, scope: str = "title",
    ) -> tuple[List[Dict[str, Any]], int]:
        return search_sessions(self.db, user_id, query, page, page_size, scope)


class ChatMessageRepository:
    """Repository for chat message operations."""

    def __init__(self, db: Session):
        self.db = db

    def get_by_id(self, message_id: str) -> Optional[ChatMessage]:
        return self.db.query(ChatMessage).filter(ChatMessage.message_id == message_id).first()

    def list_by_chat(
        self, chat_id: str, page: int = 1, page_size: int = 50,
        *, newest_first: bool = False, display_only: bool = False,
    ) -> tuple[List[ChatMessage], int]:
        query = self.db.query(ChatMessage).filter(ChatMessage.chat_id == chat_id, ChatMessage.role != "system")
        total = query.count()
        if display_only:
            query = display_query(self.db, chat_id)
        order = ChatMessage.chat_seq.desc() if newest_first else ChatMessage.chat_seq
        messages = query.order_by(order).offset((page - 1) * page_size).limit(page_size).all()
        if newest_first:
            messages.reverse()
        return messages, total

    def list_recent_by_chat(
        self, chat_id: str, *, limit: int = 8, before_seq: Optional[int] = None, metadata_only: bool = False,
    ) -> List[ChatMessage]:
        selected = (ChatMessage.chat_seq, ChatMessage.extra_data) if metadata_only else (ChatMessage,)
        query = self.db.query(*selected).filter(ChatMessage.chat_id == chat_id, ChatMessage.role.in_(("user", "assistant")))
        if before_seq is not None:
            query = query.filter(ChatMessage.chat_seq <= before_seq)
        messages = query.order_by(ChatMessage.chat_seq.desc()).limit(max(1, limit)).all()
        messages.reverse()
        return messages

    def count_visible_through_seq(self, chat_id: str, covered_seq: int) -> int:
        return int(
            self.db.query(ChatMessage).filter(
                ChatMessage.chat_id == chat_id, ChatMessage.role != "system", ChatMessage.chat_seq <= int(covered_seq)
            ).count()
        )

    def create(self, message_data: Dict[str, Any], *, commit: bool = True) -> ChatMessage:
        clean = strip_nul(message_data)
        if clean.get("chat_seq") is None:
            next_seq = reserve_chat_message_sequences(self.db, str(clean.get("chat_id") or ""), 1)
            if next_seq is not None:
                clean["chat_seq"] = next_seq
        clean["created_at"] = utc_now()
        return create_record(self.db, ChatMessage, clean, commit=commit)

    def update(self, message_id: str, update_data: Dict[str, Any], *, commit: bool = True) -> Optional[ChatMessage]:
        message = self.get_by_id(message_id)
        if not message:
            return None
        for key, value in update_data.items():
            setattr(message, key, strip_nul(value))
        if commit:
            self.db.commit()
            self.db.refresh(message)
        else:
            self.db.flush()
        return message

    def update_extra_data(self, message_id: str, patch: Dict[str, Any]) -> Optional[ChatMessage]:
        """Atomically merge top-level keys into ``extra_data`` (metadata column)."""
        patch = strip_nul(patch)
        if not patch:
            return self.get_by_id(message_id)
        found = merge_json(self.db, ChatMessage.extra_data, ChatMessage.message_id == message_id, patch)
        self.db.commit()
        if not found:
            return None
        message = self.get_by_id(message_id)
        if message is not None:
            self.db.refresh(message)
        return message
