"""Create, list, update and delete chat sessions, with ownership and sharing checks."""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional, Tuple

from core.foundation.auth.edition import ChatAccessLevel, resolve_chat_access
from core.foundation.db.json_merge import merge_json
from core.foundation.db.models import ChatSession
from core.foundation.db.reserved_chats import reserved_chat_owner, runtime_chat


def _audit(
    self, user_id: str, action: str, chat_id: str, details: Optional[Dict[str, Any]] = None
) -> None:
    payload: Dict[str, Any] = {
        "user_id": user_id,
        "action": action,
        "resource_type": "chat_session",
        "resource_id": chat_id,
        "status": "success",
    }
    if details is not None:
        payload["details"] = details
    self.audit_repo.create(payload)


def create_session(
    self,
    user_id: str,
    title: str = "新对话",
    extra_data: Dict = None,
    chat_id: Optional[str] = None,
    project_id: Optional[str] = None,
) -> ChatSession:
    """Create a new chat session (reusing ``chat_id`` if it already belongs to ``user_id``)."""
    if chat_id:
        existing = self.session_repo.get_by_id(chat_id)
        if existing:
            if existing.user_id == user_id:
                return existing
            chat_id = None
    session = self.session_repo.create(
        {
            "chat_id": chat_id or f"chat_{uuid.uuid4().hex[:16]}",
            "user_id": user_id,
            "title": title,
            "extra_data": extra_data or {},
            "project_id": project_id,
        }
    )
    _audit(self, user_id, "chat.session.created", session.chat_id)
    return session


def ensure_session(
    self,
    chat_id: str,
    user_id: str,
    title: str = "新对话",
    extra_data: Optional[Dict] = None,
    project_id: Optional[str] = None,
    existing: Optional[ChatSession] = None,
) -> Optional[ChatSession]:
    """Ensure a chat session exists for user and chat_id, attaching ``project_id`` on first write.

    ``existing``: the chat's row, when the caller has just read it in this transaction.
    """
    existing = existing or self.session_repo.get_by_id(chat_id)
    if existing:
        if existing.user_id != user_id:
            return None
        if extra_data and any(key not in (existing.extra_data or {}) for key in extra_data):
            # Decided again under the lock: another request may have set the key meanwhile.
            stored = (
                self.db.query(ChatSession.extra_data)
                .filter(ChatSession.chat_id == chat_id)
                .with_for_update()
                .scalar()
            ) or {}
            merge_json(
                self.db,
                ChatSession.extra_data,
                ChatSession.chat_id == chat_id,
                {key: value for key, value in extra_data.items() if key not in stored},
            )
            self.db.commit()
            self.db.refresh(existing)
        session = existing
    else:
        session = self.create_session(
            user_id=user_id,
            title=title,
            extra_data=extra_data or {},
            chat_id=chat_id,
            project_id=project_id,
        )
    if session is not None and project_id and not session.project_id:
        session.project_id = project_id
        self.db.commit()
    return session


def list_sessions(
    self,
    user_id: str,
    page: int = 1,
    page_size: int = 20,
    pinned_only: bool = False,
    favorite_only: bool = False,
    exclude_automation: bool = False,
) -> Tuple[List[ChatSession], int, int]:
    """List chat sessions with pagination."""
    sessions, total = self.session_repo.list_by_user(
        user_id,
        page,
        page_size,
        pinned_only,
        favorite_only,
        exclude_automation=exclude_automation,
    )
    return sessions, total, (total + page_size - 1) // page_size


def get_session(self, chat_id: str, user_id: str) -> Optional[ChatSession]:
    """Get chat session with ownership check."""
    if reserved_chat_owner(chat_id):
        return None
    session = self.session_repo.get_by_id(chat_id)
    return None if (session and session.user_id != user_id) else session


def owned_session_ids(self, chat_ids, user_id: str) -> set[str]:
    """The ids among ``chat_ids`` that :func:`get_session` returns for ``user_id``, in one query."""
    candidates = [cid for cid in dict.fromkeys(chat_ids) if not reserved_chat_owner(cid)]
    if not candidates:
        return set()
    rows = self.db.query(ChatSession.chat_id).filter(
        ChatSession.chat_id.in_(candidates),
        ChatSession.deleted_at.is_(None),
        ChatSession.user_id == user_id,
    )
    return {chat_id for (chat_id,) in rows}


def get_session_with_access(
    self, chat_id: str, user_id: str
) -> Optional[Tuple[ChatSession, ChatAccessLevel]]:
    """Get a session in a sharing context with its resolved access level."""
    return None if reserved_chat_owner(chat_id) else _with_access(self, chat_id, user_id)


def get_runtime_session_with_access(
    self, chat_id: str, user_id: str
) -> Optional[Tuple[ChatSession, ChatAccessLevel]]:
    """``get_session_with_access`` including module runtime chats."""
    return (
        _with_access(self, chat_id, user_id)
        if runtime_chat(chat_id)
        else get_session_with_access(self, chat_id, user_id)
    )


def _with_access(self, chat_id, user_id):
    session = self.session_repo.get_by_id(chat_id)
    if session is None:
        return None
    level = resolve_chat_access(self.db, user_id, session)
    return None if level == "none" else (session, level)


def _apply_update(
    self, session: ChatSession, fields: Dict[str, Any], actor_user_id: str
) -> Optional[ChatSession]:
    normalized = dict(fields)
    updated = self.session_repo.update(session.chat_id, normalized)
    if updated is not None and isinstance(normalized.get("extra_data"), dict):
        normalized["extra_data"] = dict(updated.extra_data or {})
    _audit(self, actor_user_id, "chat.session.updated", session.chat_id, details=normalized)
    return updated


def update_session_fields(
    self,
    chat_id: str,
    fields: Dict[str, Any],
    *,
    actor_user_id: Optional[str] = None,
) -> Optional[ChatSession]:
    """Field update without ownership check (for sharing contexts; merges ``extra_data``)."""
    session = self.session_repo.get_by_id(chat_id)
    return (
        None
        if session is None
        else _apply_update(self, session, fields, actor_user_id or session.user_id)
    )


def delete_session_force(self, chat_id: str, *, actor_user_id: str) -> bool:
    """Forced soft-delete in a sharing context (no ownership check)."""
    session = self.session_repo.get_by_id(chat_id)
    if session is None:
        return False
    result = self.session_repo.soft_delete(chat_id)
    if result:
        _audit(
            self,
            actor_user_id,
            "chat.session.deleted",
            chat_id,
            details={
                "owner_user_id": session.user_id,
                "deleted_by_owner": session.user_id == actor_user_id,
            },
        )
    return result


def update_session(
    self, chat_id: str, user_id: str, update_data: Dict[str, Any]
) -> Optional[ChatSession]:
    """Update chat session."""
    session = self.get_session(chat_id, user_id)
    return None if not session else _apply_update(self, session, update_data, user_id)


def search_sessions(
    self,
    user_id: str,
    query: str,
    page: int = 1,
    page_size: int = 20,
    scope: str = "title",
) -> Tuple[list, int]:
    """Search chat sessions by title (and optionally message content)."""
    return self.session_repo.search(user_id, query, page, page_size, scope=scope)
