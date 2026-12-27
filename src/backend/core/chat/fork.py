"""Atomic, owner-scoped snapshots of a conversation's settled history."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timezone
from typing import Callable, Optional
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from core.auth.edition import resolve_project_access
from core.chat.session_preferences import inherit_session_preferences
from core.db.models import ChatMessage, ChatRun, ChatSession, Project
from core.db.reserved_chats import reserved_chat_error, reserved_chat_owner, side_chat
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

MESSAGE_FIELDS = {
    "segments", "attachments", "artifacts", "workspace_files", "sources", "citations",
    "is_markdown", "warnings", "cancelled", "duration_ms", "quoted_follow_up",
    "referenced_chats", "_context_item", "hidden_in_chat", "skill_id", "skill_name",
    "plugin_id", "plugin_name", "connector_id", "connector_name", "mention_agent_id",
    "mention_name", "mention_source", "agent_source_profile", "invocation",
    "follow_up_questions", "forked_usage", "agent_id", "agent_profile",
    "mention_agent_profile", "model_provider_id", "plan_snapshot", "ontology_governance",
}
MESSAGE_REFERENCE_FIELDS = {
    "message_id", "source_message_id", "parent_message_id", "user_message_id", "assistant_message_id",
}


class ChatForkError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code = status, code


def _remap_references(value, ids):
    if isinstance(value, list):
        return [_remap_references(item, ids) for item in value]
    if isinstance(value, dict):
        return {
            k: (ids.get(v, v) if k in MESSAGE_REFERENCE_FIELDS and isinstance(v, str) else _remap_references(v, ids))
            for k, v in value.items()
        }
    return deepcopy(value)


def fork_message_metadata(source: dict, ids: dict) -> dict:
    result = _remap_references({k: v for k, v in source.items() if k in MESSAGE_FIELDS}, ids)
    result["forked_history"] = True
    return result


def _lock_chat_session(db: Session, chat_id: str, *, owner_user_id: Optional[str] = None) -> int:
    # First statement acquires a write tx on SQLite and coordinates Postgres without FK blocking.
    conds = [ChatSession.chat_id == chat_id, ChatSession.deleted_at.is_(None)]
    if owner_user_id is not None:
        conds.append(ChatSession.user_id == owner_user_id)
    return db.execute(
        update(ChatSession)
        .where(*conds)
        .values(next_message_seq=ChatSession.next_message_seq, updated_at=ChatSession.updated_at)
        .execution_options(synchronize_session=False)
    ).rowcount


def _run_idempotent_session_tx(
    db: Session,
    destination_id: str,
    on_race: Callable[[ChatSession], object],
    body: Callable[[], object],
):
    try:
        return body()
    except IntegrityError:
        db.rollback()
        winner = db.get(ChatSession, destination_id)
        if winner is None:
            raise
        try:
            return on_race(winner)
        finally:
            db.rollback()
    except BaseException:
        db.rollback()
        raise


class ChatForkService:
    def __init__(self, db: Session):
        self.db = db

    def fork(
        self,
        source_id: str,
        user_id: str,
        request_id: UUID,
        through_message_id: str | None = None,
        title: str | None = None,
    ) -> ChatSession:
        if reserved_chat_owner(source_id):
            from fastapi import HTTPException
            raise HTTPException(status_code=403, detail=reserved_chat_error(source_id))
        if side_chat(source_id):
            raise ChatForkError(409, "fork_source_invalid", "侧边对话不能创建分支")
        destination_id = "chat_" + uuid5(NAMESPACE_URL, f"hugagent/chat-fork/{user_id}/{request_id}").hex
        fingerprint = json.dumps([source_id, through_message_id, title], ensure_ascii=False, separators=(",", ":"))

        def _body() -> ChatSession:
            if not _lock_chat_session(self.db, source_id, owner_user_id=user_id):
                raise ChatForkError(404, "chat_not_found", "会话不存在或无权创建分支")
            source = self.db.get(ChatSession, source_id)
            if source.project_id:
                project = self.db.get(Project, source.project_id)
                if resolve_project_access(self.db, user_id, project).level == "none":
                    raise ChatForkError(404, "project_not_found", "原聊天所属项目已不可访问")
            existing = self.db.get(ChatSession, destination_id)
            if existing is not None:
                result = self._retry(existing, fingerprint, user_id)
                self.db.commit()
                return result
            rows = self._prefix(source_id, through_message_id)
            ids = {row.message_id: "msg_" + uuid4().hex for row in rows}
            now = datetime.now(timezone.utc)
            metadata = inherit_session_preferences(source.extra_data)
            metadata.update({
                "title_manually_set": True,
                "_fork_request": fingerprint,
                "fork": {
                    "source_chat_id": source_id, "source_message_id": rows[-1].message_id,
                    "source_chat_seq": rows[-1].chat_seq, "source_title": source.title,
                    "message_count": len(rows), "created_at": now.isoformat(),
                },
            })
            destination = ChatSession(
                chat_id=destination_id, user_id=user_id,
                title=title or (source.title[:493] + " · 分支"),
                project_id=source.project_id, extra_data=metadata,
                message_count=len(rows), next_message_seq=len(rows) + 1,
                created_at=now, updated_at=now, last_message_at=now,
                pinned=False, favorite=False, archived=False,
            )
            self.db.add(destination)
            self.db.flush()
            for seq, row in enumerate(rows, 1):
                extra = fork_message_metadata(row.extra_data or {}, ids)
                if row.usage is not None:
                    extra["forked_usage"] = deepcopy(row.usage)
                self.db.add(ChatMessage(
                    chat_id=destination_id, message_id=ids[row.message_id], chat_seq=seq,
                    role=row.role, content=row.content, model=row.model,
                    thinking=deepcopy(row.thinking), tool_calls=deepcopy(row.tool_calls),
                    model_steps=deepcopy(row.model_steps), usage=None,
                    error=deepcopy(row.error), created_at=row.created_at, extra_data=extra,
                ))
            self.db.commit()
            return destination

        return _run_idempotent_session_tx(
            self.db, destination_id, lambda w: self._retry(w, fingerprint, user_id), _body
        )

    @staticmethod
    def _retry(existing, fingerprint, user_id):
        if existing.user_id != user_id or (existing.extra_data or {}).get("_fork_request") != fingerprint:
            raise ChatForkError(409, "fork_request_conflict", "同一创建请求不能用于不同的分支参数")
        if existing.deleted_at is not None:
            raise ChatForkError(409, "fork_deleted", "该请求创建的分支已被删除，请重新创建")
        return existing

    def _prefix(self, source_id, through_message_id):
        rows, candidates = settled_assistant_candidates(self.db, source_id)
        if through_message_id:
            target = next((r for r in rows if r.message_id == through_message_id), None)
            if target is None:
                raise ChatForkError(404, "message_not_found", "分叉位置不存在")
            if target not in candidates:
                raise ChatForkError(409, "fork_boundary_unavailable", "请从已结束的助手回复创建分支")
        else:
            target = candidates[-1] if candidates else None
        if target is None:
            raise ChatForkError(409, "fork_empty", "当前聊天还没有可创建分支的完整回复")
        return (
            self.db.query(ChatMessage)
            .filter(
                ChatMessage.chat_id == source_id,
                ChatMessage.role != "system",
                ChatMessage.chat_seq <= target.chat_seq,
            )
            .order_by(ChatMessage.chat_seq)
            .all()
        )


def settled_assistant_candidates(db: Session, chat_id: str):
    """The position of a chat's non-system rows, and of its answers settled before any running writer.

    Rows carry ``message_id``, ``role`` and ``chat_seq`` only: choosing a boundary needs no content.
    """
    active = db.query(ChatRun).filter(ChatRun.chat_id == chat_id, ChatRun.writer_slot == "main").first()
    rows = (
        db.query(ChatMessage.message_id, ChatMessage.role, ChatMessage.chat_seq)
        .filter(ChatMessage.chat_id == chat_id, ChatMessage.role != "system")
        .order_by(ChatMessage.chat_seq)
        .all()
    )
    active_seq = None
    if active is not None:
        active_seq = active.user_chat_seq or active.assistant_chat_seq
        if active_seq is None:
            positions = [r.chat_seq for r in rows if r.message_id in (active.message_id, active.user_message_id)]
            active_seq = min(positions) if positions else 0
    candidates = [r for r in rows if r.role == "assistant" and (active_seq is None or r.chat_seq < active_seq)]
    return rows, candidates
