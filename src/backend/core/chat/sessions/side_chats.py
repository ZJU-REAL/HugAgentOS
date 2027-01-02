"""Side chats: hidden child conversations opened from a passage of an ordinary chat."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import NAMESPACE_URL, UUID, uuid5

from core.agent.context.additions.parent_background import PARENT_CONTEXT_HEADER
from core.agent.context.compaction import is_summary_row, render_content_for_summary
from core.chat.compaction.history import checkpoint_covered_answer, normalize_rows
from core.chat.compaction.service import live_run_ids, rows_after_seq
from core.chat.service import ChatService
from core.chat.sessions.fork import (
    inherit_session_preferences,
    lock_chat_session,
    run_idempotent_session_tx,
    settled_assistant_candidates,
)
from core.foundation.auth.edition import resolve_project_access
from core.foundation.config import settings as config_settings
from core.foundation.db.constants import BACKGROUND_CHAT_PREFIX, SIDE_CHAT_PREFIX
from core.foundation.db.models import ChatRun, ChatSession, Project
from core.foundation.db.reserved_chats import reserved_chat_owner, side_chat
from core.foundation.infra.logging import get_logger
from core.runs.constants import LIVE_STATUSES
from sqlalchemy import func
from sqlalchemy.orm import Session

logger = get_logger(__name__)

SIDE_OF_KEY = "side_of"
_REQUEST_KEY = "_side_chat_request"
DEFAULT_TITLE = "侧边对话"
TITLE_CHARS = 30
PARENT_CONTEXT_MAX_CHARS = 40_000
_ROLE_LABELS = {"user": "用户", "human": "用户", "assistant": "助手", "ai": "助手"}


class SideChatError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code = status, code


def side_chat_id(user_id: str, request_id: UUID) -> str:
    return SIDE_CHAT_PREFIX + uuid5(NAMESPACE_URL, f"hugagent/side-chat/{user_id}/{request_id}").hex


def side_of(session: Optional[ChatSession]) -> Optional[Dict[str, Any]]:
    """The side chat's anchor record, or None for a row not created as a side chat."""
    value = ((session.extra_data or {}) if session is not None else {}).get(SIDE_OF_KEY)
    return value if isinstance(value, dict) and value.get("parent_chat_id") else None


def _title(quote_text: str) -> str:
    text = re.sub(r"\s+", " ", quote_text or "").strip()
    if not text:
        return DEFAULT_TITLE
    return text[:TITLE_CHARS] + ("…" if len(text) > TITLE_CHARS else "")


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value is not None else None


def side_chat_view(session: ChatSession, running: bool) -> Dict[str, Any]:
    anchor = side_of(session) or {}
    return {
        "chat_id": session.chat_id,
        "parent_chat_id": session.parent_chat_id or anchor.get("parent_chat_id"),
        "title": session.title,
        "anchor_message_id": anchor.get("anchor_message_id"),
        "anchor_seq": anchor.get("anchor_seq"),
        "quote": anchor.get("quote"),
        "message_count": session.message_count or 0,
        "running": bool(running),
        "created_at": _iso(session.created_at),
        "updated_at": _iso(session.updated_at),
        "last_message_at": _iso(session.last_message_at),
    }


def _running_chat_ids(db: Session, chat_ids: List[str]) -> set:
    if not chat_ids:
        return set()
    return {
        cid
        for (cid,) in db.query(ChatRun.chat_id)
        .filter(ChatRun.chat_id.in_(chat_ids), ChatRun.status.in_(LIVE_STATUSES))
        .distinct()
        .all()
    }


def child_side_chat_ids(db: Session, parent_id: str) -> List[str]:
    return [
        cid
        for (cid,) in db.query(ChatSession.chat_id)
        .filter(ChatSession.parent_chat_id == parent_id, ChatSession.deleted_at.is_(None))
        .all()
    ]


def _new_side_chat(
    parent: ChatSession, chat_id: str, anchor, quote: Optional[Dict[str, Any]], fingerprint: str
) -> ChatSession:
    now = datetime.now(timezone.utc)
    return ChatSession(
        chat_id=chat_id,
        user_id=parent.user_id,
        title=_title((quote or {}).get("text") or ""),
        project_id=parent.project_id,
        parent_chat_id=parent.chat_id,
        extra_data={
            **inherit_session_preferences(parent.extra_data),
            "title_manually_set": True,
            _REQUEST_KEY: fingerprint,
            SIDE_OF_KEY: {
                "parent_chat_id": parent.chat_id,
                "anchor_message_id": anchor.message_id,
                "anchor_seq": anchor.chat_seq,
                "quote": quote,
                "created_at": now.isoformat(),
            },
        },
        message_count=0,
        next_message_seq=1,
        created_at=now,
        updated_at=now,
        last_message_at=None,
        pinned=False,
        favorite=False,
        archived=False,
    )


class SideChatService:
    def __init__(self, db: Session):
        self.db = db

    def _accessible_parent(self, parent_id: str, user_id: str) -> ChatSession:
        pair = ChatService(self.db).get_session_with_access(parent_id, user_id)
        if pair is None:
            raise SideChatError(404, "chat_not_found", "会话不存在或无权访问")
        parent = pair[0]
        if str(parent.user_id) != str(user_id):
            raise SideChatError(409, "side_chat_parent_invalid", "只能在自己的对话中打开侧边对话")
        if side_chat(parent_id) or parent_id.startswith(BACKGROUND_CHAT_PREFIX):
            raise SideChatError(409, "side_chat_parent_invalid", "只能在普通对话中打开侧边对话")
        if parent.project_id:
            project = self.db.get(Project, parent.project_id)
            if resolve_project_access(self.db, user_id, project).level == "none":
                raise SideChatError(404, "chat_not_found", "原聊天所属项目已不可访问")
        return parent

    def create(
        self,
        parent_id: str,
        user_id: str,
        request_id: UUID,
        anchor_message_id: Optional[str],
        quote: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        if reserved_chat_owner(parent_id):
            raise SideChatError(404, "chat_not_found", "会话不存在或无权访问")
        destination_id = side_chat_id(user_id, request_id)
        fingerprint = json.dumps(
            [parent_id, anchor_message_id, quote],
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )

        def create() -> Dict[str, Any]:
            lock_chat_session(self.db, parent_id)
            existing = self.db.get(ChatSession, destination_id)
            if existing is not None:
                view = self._retry(existing, fingerprint, user_id)
                self.db.commit()
                return view
            parent = self._accessible_parent(parent_id, user_id)
            anchor = self._anchor(parent_id, anchor_message_id)
            session = _new_side_chat(parent, destination_id, anchor, quote, fingerprint)
            self.db.add(session)
            self.db.commit()
            return side_chat_view(session, running=False)

        return run_idempotent_session_tx(
            self.db, destination_id, lambda w: self._retry(w, fingerprint, user_id), create
        )

    def _retry(self, existing: ChatSession, fingerprint: str, user_id: str) -> Dict[str, Any]:
        if (
            existing.user_id != user_id
            or (existing.extra_data or {}).get(_REQUEST_KEY) != fingerprint
        ):
            raise SideChatError(
                409, "side_chat_request_conflict", "同一创建请求不能用于不同的侧边对话参数"
            )
        if existing.deleted_at is not None:
            raise SideChatError(
                409, "side_chat_request_conflict", "该请求创建的侧边对话已被删除，请重新创建"
            )
        return side_chat_view(
            existing, existing.chat_id in _running_chat_ids(self.db, [existing.chat_id])
        )

    def _anchor(self, parent_id: str, anchor_message_id: Optional[str]):
        rows, candidates = settled_assistant_candidates(self.db, parent_id)
        if anchor_message_id:
            target = next((r for r in rows if r.message_id == anchor_message_id), None)
            settled_before = candidates[-1].chat_seq if candidates else None
            if target is None or settled_before is None or target.chat_seq > settled_before:
                raise SideChatError(
                    409, "side_chat_anchor_invalid", "请从已结束的回复中选择内容再提问"
                )
            return target
        if not candidates:
            raise SideChatError(409, "side_chat_empty", "当前聊天还没有可提问的完整回复")
        return candidates[-1]

    def list(self, parent_id: str, user_id: str) -> List[Dict[str, Any]]:
        self._accessible_parent(parent_id, user_id)
        rows = (
            self.db.query(ChatSession)
            .filter(
                ChatSession.parent_chat_id == parent_id,
                ChatSession.user_id == user_id,
                ChatSession.deleted_at.is_(None),
                ChatSession.chat_id.startswith(SIDE_CHAT_PREFIX),
            )
            .order_by(
                func.coalesce(ChatSession.last_message_at, ChatSession.created_at).desc(),
                ChatSession.chat_id.desc(),
            )
            .all()
        )
        running = _running_chat_ids(self.db, [row.chat_id for row in rows])
        return [side_chat_view(row, row.chat_id in running) for row in rows]


def _render_row(row: Dict[str, Any]) -> str:
    text = render_content_for_summary(row.get("content")).strip()
    if not text:
        return ""
    return f"【{_ROLE_LABELS.get(str(row.get('role') or 'user'), '工具')}】\n{text}"


def _parent_rows(chat_service: Any, parent_id: str, anchor_seq: int) -> List[Dict[str, Any]]:
    """The parent's model-facing history up to ``anchor_seq``, checkpoint-aware."""
    ckpt = (
        chat_service.get_latest_compaction_checkpoint(parent_id)
        if config_settings.settings.compaction.enabled
        else None
    )
    replacement: List[Dict[str, Any]] = []
    covered = 0
    if ckpt is not None:
        replacement = list((ckpt.extra_data or {}).get("replacement_history") or [])
        covered = chat_service.checkpoint_covered_seq(ckpt)
        if int(covered) > int(anchor_seq):
            replacement = [row for row in replacement if is_summary_row(row)]
    rows = rows_after_seq(chat_service, parent_id, covered, through_seq=anchor_seq, repair=False)
    return replacement + normalize_rows(
        rows, live_run_ids(chat_service, rows), covered_answer=checkpoint_covered_answer(ckpt)
    )


def parent_context_message(
    chat_service: Any, chat_id: str, user_id: str
) -> Optional[Dict[str, Any]]:
    """The read-only parent background for one turn of side chat ``chat_id``."""
    anchor = side_of(chat_service.session_repo.get_by_id(chat_id))
    if anchor is None:
        return None
    parent_id = str(anchor["parent_chat_id"])
    try:
        if chat_service.get_session_with_access(parent_id, user_id) is None:
            return None
        rows = _parent_rows(chat_service, parent_id, int(anchor.get("anchor_seq") or 0))
    except Exception:  # noqa: BLE001 — background is optional; the turn must still run
        logger.warning("side chat %s: parent context unavailable", chat_id, exc_info=True)
        return None
    blocks = [block for block in (_render_row(row) for row in rows) if block]
    if not blocks:
        return None
    transcript = "\n\n".join(blocks)
    if len(transcript) > PARENT_CONTEXT_MAX_CHARS:
        transcript = "（更早的内容已省略）\n…" + transcript[-PARENT_CONTEXT_MAX_CHARS:]
    return {
        "role": "user",
        "content": f"{PARENT_CONTEXT_HEADER}\n\n<main_conversation>\n{transcript}\n</main_conversation>",
    }


def side_chat_history(
    chat_service: Any, chat_id: str, user_id: str, messages: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Prepend the parent background to a side chat's own history; others pass through."""
    if not side_chat(chat_id):
        return messages
    background = parent_context_message(chat_service, chat_id, user_id)
    return [background, *messages] if background else messages
