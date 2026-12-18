"""Side chats: hidden child conversations opened from a passage of an ordinary chat.

A side chat (``side_…`` id, ``core.db.constants.SIDE_CHAT_PREFIX``) is an ordinary
chat row the user owns, reachable by id like any chat, but listed only under its parent
(``chat_sessions.parent_chat_id``). It copies no messages: each turn reads the parent's
history live, up to the anchor captured at creation (``metadata.side_of``), and frames it
as read-only background ahead of the side chat's own history. Nothing is ever written
into the parent, and the side chat holds its own writer slot, so it can run while the
parent runs.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.auth.edition import resolve_project_access
from core.chat.fork import settled_assistant_candidates
from core.chat.session_preferences import inherit_session_preferences
from core.db.models import ChatRun, ChatSession, Project
from core.db.reserved_chats import reserved_chat_owner, side_chat
from core.db.constants import BACKGROUND_CHAT_PREFIX, SIDE_CHAT_PREFIX
from core.infra.logging import get_logger
from core.llm.context.parent_background import PARENT_CONTEXT_HEADER

logger = get_logger(__name__)

SIDE_OF_KEY = "side_of"
_REQUEST_KEY = "_side_chat_request"
DEFAULT_TITLE = "侧边对话"
TITLE_CHARS = 30
# Upper bound of the rendered parent transcript, in characters. The part nearest the
# anchor is kept: it is what the selected passage is about.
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
    from core.runs.constants import LIVE_STATUSES

    return {
        chat_id
        for (chat_id,) in db.query(ChatRun.chat_id)
        .filter(ChatRun.chat_id.in_(chat_ids), ChatRun.status.in_(LIVE_STATUSES))
        .distinct()
        .all()
    }


def child_side_chat_ids(db: Session, parent_id: str) -> List[str]:
    return [
        chat_id
        for (chat_id,) in db.query(ChatSession.chat_id)
        .filter(ChatSession.parent_chat_id == parent_id, ChatSession.deleted_at.is_(None))
        .all()
    ]


class SideChatService:
    def __init__(self, db: Session):
        self.db = db

    def _accessible_parent(self, parent_id: str, user_id: str) -> ChatSession:
        from core.chat.service import ChatService

        pair = ChatService(self.db).get_session_with_access(parent_id, user_id)
        if pair is None:
            raise SideChatError(404, "chat_not_found", "会话不存在或无权访问")
        parent = pair[0]
        # Only the parent's owner opens side chats on it. A side chat is the owner's
        # scratch space beside their own conversation; it is deleted with the parent,
        # which must never destroy another user's data (team readers can fork instead).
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
        try:
            # First statement must acquire a write transaction on SQLite; on Postgres
            # this non-key UPDATE orders the anchor read against admission and history
            # rewrites of the parent (same reasoning as ``core.chat.fork``).
            self.db.execute(
                update(ChatSession)
                .where(ChatSession.chat_id == parent_id, ChatSession.deleted_at.is_(None))
                .values(
                    next_message_seq=ChatSession.next_message_seq,
                    updated_at=ChatSession.updated_at,
                )
                .execution_options(synchronize_session=False)
            )
            existing = self.db.get(ChatSession, destination_id)
            if existing is not None:
                result = self._retry(existing, fingerprint, user_id)
                self.db.commit()
                return result
            parent = self._accessible_parent(parent_id, user_id)
            anchor = self._anchor(parent_id, anchor_message_id)
            now = datetime.now(timezone.utc)
            metadata = inherit_session_preferences(parent.extra_data)
            metadata.update(
                {
                    "title_manually_set": True,
                    _REQUEST_KEY: fingerprint,
                    SIDE_OF_KEY: {
                        "parent_chat_id": parent_id,
                        "anchor_message_id": anchor.message_id,
                        "anchor_seq": anchor.chat_seq,
                        "quote": quote,
                        "created_at": now.isoformat(),
                    },
                }
            )
            session = ChatSession(
                chat_id=destination_id,
                user_id=user_id,
                title=_title((quote or {}).get("text") or ""),
                project_id=parent.project_id,
                parent_chat_id=parent_id,
                extra_data=metadata,
                message_count=0,
                next_message_seq=1,
                created_at=now,
                updated_at=now,
                last_message_at=None,
                pinned=False,
                favorite=False,
                archived=False,
            )
            self.db.add(session)
            self.db.commit()
            return side_chat_view(session, running=False)
        except IntegrityError:
            self.db.rollback()
            # Same request racing itself on the target primary key.
            winner = self.db.get(ChatSession, destination_id)
            if winner is None:
                raise
            try:
                return self._retry(winner, fingerprint, user_id)
            finally:
                self.db.rollback()
        except BaseException:
            self.db.rollback()
            raise

    def _retry(self, existing: ChatSession, fingerprint: str, user_id: str) -> Dict[str, Any]:
        if existing.user_id != user_id or (existing.extra_data or {}).get(_REQUEST_KEY) != fingerprint:
            raise SideChatError(
                409, "side_chat_request_conflict", "同一创建请求不能用于不同的侧边对话参数"
            )
        if existing.deleted_at is not None:
            raise SideChatError(
                409, "side_chat_request_conflict", "该请求创建的侧边对话已被删除，请重新创建"
            )
        running = existing.chat_id in _running_chat_ids(self.db, [existing.chat_id])
        return side_chat_view(existing, running)

    def _anchor(self, parent_id: str, anchor_message_id: Optional[str]):
        rows, candidates = settled_assistant_candidates(self.db, parent_id)
        if anchor_message_id:
            target = next((r for r in rows if r.message_id == anchor_message_id), None)
            # Any settled row may anchor (a passage of a user message too); a row the
            # parent's running writer may still rewrite may not.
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
        if reserved_chat_owner(parent_id):
            raise SideChatError(404, "chat_not_found", "会话不存在或无权访问")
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


# ── Parent context for a side chat's turn ────────────────────────────────────


def _render_row(row: Dict[str, Any]) -> str:
    from core.llm.context.compaction import render_content_for_summary

    text = render_content_for_summary(row.get("content")).strip()
    if not text:
        return ""
    label = _ROLE_LABELS.get(str(row.get("role") or "user"), "工具")
    return f"【{label}】\n{text}"


def _parent_rows(chat_service: Any, parent_id: str, anchor_seq: int) -> List[Dict[str, Any]]:
    """The parent's model-facing history up to ``anchor_seq``, checkpoint-aware.

    A checkpoint's ``replacement_history`` is the summary followed by a verbatim tail
    of recent turns. When the checkpoint covers rows past the anchor
    (``covered_seq > anchor_seq``) that tail holds whole parent turns from after the
    anchor, so only the summary is kept (it may still mention later facts — rebuilding
    an exact prefix would mean replaying every raw row of a compacted chat each turn).
    Otherwise the full replacement is used and raw rows continue it up to the anchor.
    """
    from core.chat.compaction.history import normalize_rows
    from core.chat.compaction.service import _live_run_ids
    from core.config import settings as config_settings
    from core.db.models import ChatMessage

    ckpt = (
        chat_service.get_latest_compaction_checkpoint(parent_id)
        if config_settings.settings.compaction.enabled
        else None
    )
    replacement: List[Dict[str, Any]] = []
    covered = 0
    if ckpt is not None:
        from core.llm.context.compaction import _is_summary_row

        replacement = list((ckpt.extra_data or {}).get("replacement_history") or [])
        covered = chat_service._checkpoint_covered_seq(ckpt)
        if int(covered) > int(anchor_seq):
            replacement = [row for row in replacement if _is_summary_row(row)]
    rows = (
        chat_service.db.query(ChatMessage)
        .filter(
            ChatMessage.chat_id == parent_id,
            ChatMessage.chat_seq > int(covered),
            ChatMessage.chat_seq <= int(anchor_seq),
        )
        .order_by(ChatMessage.chat_seq)
        .all()
    )
    return replacement + normalize_rows(rows, _live_run_ids(chat_service, rows))


def parent_context_message(chat_service: Any, chat_id: str, user_id: str) -> Optional[Dict[str, Any]]:
    """The read-only parent background for one turn of side chat ``chat_id``.

    Parent access is re-checked every turn. A parent that is gone or no longer
    accessible yields None: the side chat continues on its own history, whose first
    user message already carries the selected passage (``quoted_follow_up``).
    """
    session = chat_service.session_repo.get_by_id(chat_id)
    anchor = side_of(session)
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
