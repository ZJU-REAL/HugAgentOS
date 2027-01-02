"""Shared sessions operations; callers supply authenticated identity."""

import logging
from typing import Any, Dict

from core.chat.service import ChatService
from core.foundation.auth.edition import can_delete_session
from core.foundation.infra.exceptions import ResourceNotFoundError
from core.foundation.infra.responses import created_response, paginated_response, success_response
from fastapi import HTTPException, status
from fastapi.responses import Response
from core.workspace.files import storage
from core.chat.sessions import read_state
from sqlalchemy import or_
from sqlalchemy.orm import Session
from core.chat.edition import extend_session_view, project_move_fields, update_member_state
from core.chat.messages import project_move
from core.chat.sessions.side_chats import child_side_chat_ids
from core.foundation.db.models import ChatSession
from core.chat.operations.attachment_snapshots import release_chat_snapshots
from core.agent.mcp.chat_sessions import invalidate_chat
from core.runs import control
from core.workspace.projects.access import require_visible_project

logger = logging.getLogger(__name__)


def session_to_dict(s) -> dict:
    """Convert a ChatSession ORM object to the edition-neutral API response."""
    return {
        "chat_id": s.chat_id,
        "title": s.title,
        "user_id": s.user_id,
        "message_count": s.message_count,
        "pinned": s.pinned,
        "favorite": s.favorite,
        # Project attachment (if any) — the frontend uses this to bind the chat back to the project and auto-attaches project_id when sending new messages
        "project_id": s.project_id,
        "metadata": s.extra_data or {},
        "created_at": s.created_at.isoformat(),
        "updated_at": s.updated_at.isoformat(),
    }


def session_view_for_user(db: Session, s, user_id: str, level: str) -> dict:
    """Render a session for the current user, then let the edition extend it."""
    return extend_session_view(db, s, user_id, level, session_to_dict(s))


def list_chats(
    page=1,
    page_size=20,
    sort="-updated_at",
    filter=None,
    exclude_automation=False,
    user=None,
    db=None,
):
    """
    Get paginated list of chat sessions for the current user.

    Supports filtering by:
    - pinned=true - Only pinned sessions
    - favorite=true - Only favorite sessions
    - exclude_automation=true - Hide automation-generated sessions

    Supports sorting by:
    - -updated_at (default) - Most recently updated first
    - updated_at - Oldest updated first
    - -created_at - Most recently created first
    - created_at - Oldest created first
    """
    chat_service = ChatService(db)

    sessions, total, _total_pages = chat_service.list_sessions(
        user_id=user.user_id,
        page=page,
        page_size=page_size,
        pinned_only=filter == "pinned=true",
        favorite_only=filter == "favorite=true",
        exclude_automation=exclude_automation,
    )

    items = [session_to_dict(s) for s in sessions]

    return paginated_response(
        items=items,
        page=page,
        page_size=page_size,
        total_items=total,
        message="Chat sessions retrieved successfully",
    )


def create_chat(request, user=None, db=None):
    """
    Create a new chat session.

    The session is automatically associated with the current authenticated user.
    """
    chat_service = ChatService(db)
    if request.project_id:
        require_visible_project(db, user.user_id, request.project_id)

    session = chat_service.create_session(
        user_id=user.user_id,
        title=request.title,
        extra_data=request.metadata,
        project_id=request.project_id,
    )

    return created_response(
        data=session_to_dict(session), message="Chat session created successfully"
    )


def search_chats(q=..., scope="title", page=1, page_size=20, user=None, db=None):
    """
    Search chat sessions by title and optionally message content.

    - scope=title (default): search title only
    - scope=all: search both title and message content

    Returns sessions with match_type ("title" or "content") and matched_snippet for content matches.
    """
    chat_service = ChatService(db)

    results, total = chat_service.search_sessions(
        user_id=user.user_id,
        query=q,
        page=page,
        page_size=page_size,
        scope=scope,
    )

    items = []
    for r in results:
        item = session_to_dict(r["session"])
        item["match_type"] = r["match_type"]
        item["matched_snippet"] = r["matched_snippet"]
        items.append(item)

    return success_response(
        data={"items": items, "total": total}, message="Search completed successfully"
    )


def get_chat(chat_id, user=None, db=None):
    """获取当前用户有权读取的会话详情。"""
    chat_service = ChatService(db)

    pair = chat_service.get_session_with_access(chat_id, str(user.user_id))
    if pair is None:
        raise ResourceNotFoundError(resource_type="chat_session", resource_id=chat_id)
    session, level = pair

    return success_response(
        data=session_view_for_user(db, session, str(user.user_id), level),
        message="Chat session retrieved successfully",
    )


def mark_chat_read(chat_id, message_id, user=None, db=None):
    """Mark the chat read up to ``message_id`` for the current user (never moves back)."""
    return success_response(data=read_state.mark_chat_read(db, str(user.user_id), chat_id, message_id))


def _move_to_project(db: Session, session, user_id: str, project_id) -> Dict[str, Any]:
    """Check the move and take the side chats along; returns the chat's own changed columns.

    The messages stay as they are. The next turn reads the project from the chat, so it runs with
    the new project's instructions, files and memory.
    """
    project = require_visible_project(db, user_id, project_id) if project_id else None
    if control.get_active_run_for_chat(session.chat_id, user_id):
        # The running turn still works in the old project's files.
        raise HTTPException(status_code=409, detail="正在回答，请等回答结束后再移动")
    fields = {"project_id": project_id or None, **project_move_fields()}
    if session.message_count:
        project_move.record(
            db,
            or_(
                ChatSession.chat_id == session.chat_id,
                ChatSession.parent_chat_id == session.chat_id,
            ),
            project.name if project else None,
        )
    db.query(ChatSession).filter(ChatSession.parent_chat_id == session.chat_id).update(
        {"project_id": fields["project_id"], "updated_at": ChatSession.updated_at},
        synchronize_session=False,
    )
    return fields


def update_chat(chat_id, request, user=None, db=None):
    """更新当前用户有权修改的会话元信息。"""
    chat_service = ChatService(db)
    user_id = str(user.user_id)

    pair = chat_service.get_session_with_access(chat_id, user_id)
    if pair is None:
        raise ResourceNotFoundError(resource_type="chat_session", resource_id=chat_id)
    _, level = pair
    # Serialize metadata merges and explicit renames. Refresh the identity-map
    # object under the lock so an older PATCH cannot clear a newer rename pin.
    session = db.query(ChatSession).filter(
        ChatSession.chat_id == chat_id,
        ChatSession.deleted_at.is_(None),
    ).populate_existing().with_for_update().one()

    if request.title is not None and level not in ("admin", "edit"):
        raise HTTPException(status_code=403, detail="只读共享会话，标题仅创建者可改")
    if request.metadata is not None and level != "admin":
        raise HTTPException(status_code=403, detail="会话元数据仅创建者可改")

    pin_change, fav_change = request.pinned, request.favorite
    if pin_change is not None or fav_change is not None:
        # In a shared chat these belong to the member; otherwise to the chat, owner only.
        if update_member_state(db, session, user_id, pinned=pin_change, favorite=fav_change):
            pin_change = fav_change = None
        elif level != "admin":
            raise HTTPException(status_code=403, detail="非共享会话的置顶/收藏仅创建者可改")

    fields: Dict[str, Any] = {}
    if "project_id" in request.model_fields_set and request.project_id != session.project_id:
        if level != "admin":
            raise HTTPException(status_code=403, detail="仅会话创建者可移动会话")
        fields.update(_move_to_project(db, session, user_id, request.project_id))
    if request.title is not None:
        fields["title"] = request.title
    if pin_change is not None:
        fields["pinned"] = pin_change
    if fav_change is not None:
        fields["favorite"] = fav_change
    if request.metadata is not None:
        fields["extra_data"] = request.metadata
    if request.title is not None or (session.extra_data or {}).get("title_manually_set"):
        # Any explicit title PATCH is a user rename, including edits by shared
        # conversation editors. Auxiliary model results must not overwrite it.
        fields["extra_data"] = {**(fields.get("extra_data") or {}), "title_manually_set": True}

    if fields:
        chat_service.update_session_fields(chat_id, fields, actor_user_id=user_id)

    # Reload and render from the current user's perspective
    pair2 = chat_service.get_session_with_access(chat_id, user_id)
    if pair2 is None:
        raise ResourceNotFoundError(resource_type="chat_session", resource_id=chat_id)
    s2, level2 = pair2
    return success_response(
        data=session_view_for_user(db, s2, user_id, level2),
        message="Chat session updated successfully",
    )


def delete_chat(chat_id, user=None, db=None):
    """软删当前用户有权管理的会话。"""
    chat_service = ChatService(db)
    user_id = str(user.user_id)

    # First check whether the session is visible to the current user — return 404 if not, to avoid leaking its existence
    pair = chat_service.get_session_with_access(chat_id, user_id)
    if pair is None:
        raise ResourceNotFoundError(resource_type="chat_session", resource_id=chat_id)
    session, _level = pair

    if not can_delete_session(db, user_id, session):
        raise HTTPException(status_code=403, detail="共享会话仅创建者或项目管理员可删")

    # Soft-deleting the parent also soft-deletes its side chats (repository cascade).
    deleted_ids = [chat_id, *child_side_chat_ids(db, chat_id)]
    for deleted_id in deleted_ids:
        invalidate_chat(deleted_id)
    chat_service.delete_session_force(chat_id, actor_user_id=user_id)
    # The upload snapshots go with the chat; My Space keeps its own copy. Best effort: the
    # chat is already deleted, a failed cleanup only leaves storage behind.
    for deleted_id in deleted_ids:
        try:
            release_chat_snapshots(db, deleted_id, storage.get_storage())
        except Exception:
            db.rollback()
            logger.warning("Failed to release upload snapshots of chat %s", deleted_id, exc_info=True)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
