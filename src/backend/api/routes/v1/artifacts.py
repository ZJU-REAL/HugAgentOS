"""My Space — user resource management API."""

import asyncio
import logging
import os
import re
import threading
from typing import Dict, List, Optional

from core.auth.backend import UserContext, get_current_user
from core.db.constants import DEFAULT_PAGE_SIZE
from core.db.engine import SessionLocal, get_db
from core.db.models import ChatMessage, ChatSession, UserShadow
from core.db.repository import ArtifactRepository
from core.db.threads import run_in_session
from core.files.artifacts.backfill import backfill_artifacts_from_messages as _backfill_artifacts_from_messages
from core.files.edition import artifact_list_scope, can_access_artifact, extend_artifact_item
from core.files.storage import get_storage
from core.infra.responses import error_response, success_response
from core.infra.time import utc_now
from fastapi import APIRouter, BackgroundTasks, Depends, Query
from features.knowledge.models import KBDocument, KBSpace
from features.knowledge.processing import vectorise_document_background
from features.knowledge.service import KBService
from pydantic import BaseModel
from sqlalchemy import desc, func
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/artifacts", tags=["artifacts"])

_BACKFILL_MARKER = "artifacts_backfilled_at"
_backfilled_users: set = set()
_backfilling_users: set = set()
_backfill_lock = threading.Lock()
_backfill_tasks: set = set()


def _backfill_already_done(db: Session, user_id: str) -> bool:
    row = db.query(UserShadow.extra_data).filter(UserShadow.user_id == user_id).first()
    return bool(row and (row[0] or {}).get(_BACKFILL_MARKER))


def _mark_backfill_done(db: Session, user_id: str) -> None:
    from core.auth.users import UserService

    UserService(db).update_user_metadata(user_id, {_BACKFILL_MARKER: utc_now().isoformat()})


def _run_backfill_once(user_id: str) -> None:
    """Run historical artifact backfill at most once per user, off the event loop."""
    with _backfill_lock:
        if user_id in _backfilled_users or user_id in _backfilling_users:
            return
        _backfilling_users.add(user_id)
    db = SessionLocal()
    try:
        if not _backfill_already_done(db, user_id):
            _backfill_artifacts_from_messages(user_id, db)
            _mark_backfill_done(db, user_id)
    except Exception:  # noqa: BLE001
        logger.warning("backfill_artifacts failed for user %s", user_id, exc_info=True)
        db.rollback()
    finally:
        db.close()
        with _backfill_lock:
            _backfilled_users.add(user_id)
            _backfilling_users.discard(user_id)


class AddArtifactToKBRequest(BaseModel):
    kb_id: str


def sanitize_chat_preview(content: Optional[str], max_len: int = 200) -> str:
    """Normalize chat preview text to a clean single paragraph."""
    if not content:
        return ""
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(content).replace("\ufeff", "").replace("\u200b", ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_len].rstrip() + "…" if len(text) > max_len else text


def _paged_data(items: list, total: int, page: int, page_size: int) -> dict:
    return {"items": items, "total": total, "page": page, "page_size": page_size, "has_more": page * page_size < total}


def _ts_iso(obj) -> Optional[str]:
    ts = obj.updated_at or obj.created_at
    return ts.isoformat() if ts else None


def _collect_artifact_kb_usage(db: Session, user_id: str, artifact_ids: List[str]) -> Dict[str, List[Dict[str, str]]]:
    if not artifact_ids:
        return {}
    usage: Dict[str, List[Dict[str, str]]] = {aid: [] for aid in artifact_ids}
    id_set = set(artifact_ids)
    rows = (
        db.query(KBDocument.extra_data, KBSpace.kb_id, KBSpace.name)
        .join(KBSpace, KBDocument.kb_id == KBSpace.kb_id)
        .filter(KBSpace.user_id == user_id, KBSpace.deleted_at.is_(None), KBDocument.deleted_at.is_(None))
        .all()
    )
    for extra_data, kb_id, kb_name in rows:
        src_id = extra_data.get("source_artifact_id") if isinstance(extra_data, dict) else None
        if src_id and src_id in id_set:
            usage.setdefault(src_id, []).append({"kb_id": kb_id, "name": kb_name})
    return usage


@router.get("/favorites", summary="收藏会话列表")
def list_favorite_chats(
    keyword: Optional[str] = Query(None, description="搜索关键字"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """获取用户收藏的会话列表（含最后消息预览，单次查询）。"""
    q = db.query(ChatSession).filter(
        ChatSession.user_id == str(user.user_id),
        ChatSession.deleted_at.is_(None),
        ChatSession.favorite == True,  # noqa: E712
    )
    if keyword:
        q = q.filter(ChatSession.title.ilike(f"%{keyword}%"))
    total = q.count()
    sessions = q.order_by(desc(ChatSession.updated_at)).offset((page - 1) * page_size).limit(page_size).all()

    previews: Dict[str, str] = {}
    if chat_ids := [s.chat_id for s in sessions]:
        rn = func.row_number().over(partition_by=ChatMessage.chat_id, order_by=desc(ChatMessage.chat_seq)).label("rn")
        subq = (
            db.query(ChatMessage.chat_id, ChatMessage.content, rn)
            .filter(ChatMessage.chat_id.in_(chat_ids), ChatMessage.role.in_(["user", "assistant"]))
            .subquery()
        )
        for cid, content in db.query(subq.c.chat_id, subq.c.content).filter(subq.c.rn == 1).all():
            previews[cid] = sanitize_chat_preview(content, max_len=200)

    items = [
        {
            "id": s.chat_id, "type": "favorite", "name": s.title or "对话",
            "source_chat_id": s.chat_id, "source_chat_title": s.title,
            "content_preview": previews.get(s.chat_id, ""), "created_at": _ts_iso(s),
        }
        for s in sessions
    ]
    return success_response(data=_paged_data(items, total, page, page_size))


def _artifact_page(
    db: Session, uid: str, *, type: Optional[str], source_kind: Optional[str],
    keyword: Optional[str], scope: str, folder_id: Optional[str], page: int, page_size: int,
):
    mime_prefix = "image/" if type == "image" else ("document" if type == "document" else None)
    personal_only = scope != "all"
    rows, total = ArtifactRepository(db).list_by_user_with_chat(
        user_id=uid, mime_prefix=mime_prefix, keyword=keyword,
        source_kind=source_kind if source_kind in ("user_upload", "ai_generated") else None,
        page=page, page_size=page_size, personal_only=personal_only,
        folder_id=folder_id if personal_only else None,
    )
    kb_usage = _collect_artifact_kb_usage(db, uid, [r["artifact"].artifact_id for r in rows])
    items = []
    for row in rows:
        art = row["artifact"]
        linked_kbs = kb_usage.get(art.artifact_id, [])
        extra = art.extra_data if isinstance(art.extra_data, dict) else {}
        items.append(extend_artifact_item(art, {
            "id": art.artifact_id,
            "type": "image" if (art.mime_type and art.mime_type.startswith("image/")) else "document",
            "name": art.filename or art.title, "mime_type": art.mime_type,
            "file_id": art.artifact_id, "size": art.size_bytes,
            "source_kind": "user_upload" if extra.get("source") == "user_upload" else "ai_generated",
            "knowledge_base_count": len(linked_kbs), "knowledge_bases": linked_kbs,
            "source_chat_id": art.chat_id, "source_chat_title": row["chat_title"] or "对话",
            "user_folder_id": art.user_folder_id, "created_at": _ts_iso(art),
        }))
    return items, total


@router.get("", summary="用户文件/图片列表")
async def list_user_artifacts(
    type: Optional[str] = Query(None, description="document | image"),
    source_kind: Optional[str] = Query(None, description="user_upload | ai_generated"),
    keyword: Optional[str] = Query(None, description="文件名搜索"),
    scope: str = Depends(artifact_list_scope),
    folder_id: Optional[str] = Query(None, description="仅 personal scope 生效：__root__=个人根目录，<id>=该个人文件夹直接子文件"),
    page: int = Query(1, ge=1),
    page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, description="每页条数，无上限"),
    user: UserContext = Depends(get_current_user),
):
    """获取当前用户有权查看的文件与图片。"""
    uid = str(user.user_id)
    if uid not in _backfilled_users:
        task = asyncio.create_task(asyncio.to_thread(_run_backfill_once, uid))
        _backfill_tasks.add(task)
        task.add_done_callback(_backfill_tasks.discard)

    items, total = await run_in_session(
        _artifact_page, uid, type=type, source_kind=source_kind, keyword=keyword,
        scope=scope, folder_id=folder_id, page=page, page_size=page_size,
    )
    return success_response(data=_paged_data(items, total, page, page_size))


@router.post("/{artifact_id}/knowledge-base", summary="资源加入知识库")
def add_artifact_to_knowledge_base(
    artifact_id: str, payload: AddArtifactToKBRequest, background_tasks: BackgroundTasks,
    user: UserContext = Depends(get_current_user), db: Session = Depends(get_db),
):
    """将有权访问的资源加入目标知识库；已存在时直接返回。"""
    uid = str(user.user_id)
    try:
        document = KBService(db).add_artifact_to_space(artifact_id=artifact_id, user_id=uid, kb_id=payload.kb_id)
    except ValueError as exc:
        return error_response(message=str(exc), code=404, status_code=404)
    except PermissionError as exc:
        return error_response(message=str(exc), code=403, status_code=403)
    if document.get("already_exists"):
        return success_response(data=document, message="该文件已在目标知识库中")

    try:
        artifact = ArtifactRepository(db).get_by_id(artifact_id)
        if artifact is None or not can_access_artifact(db, uid, artifact):
            return error_response(message="资源不存在或无权限", code=404, status_code=404)
        background_tasks.add_task(
            vectorise_document_background,
            document_id=document["document_id"], kb_id=payload.kb_id, user_id=uid,
            title=document["title"], file_bytes=get_storage().download_bytes(artifact.storage_key),
            mime_type=artifact.mime_type or "application/octet-stream",
            chunk_method=document["chunk_method"], db_url=os.getenv("DATABASE_URL", ""),
            indexing_config=document.get("indexing_config"),
        )
    except Exception:
        logger.warning("failed to queue indexing for artifact %s", artifact_id, exc_info=True)
    return success_response(data=document, message="文件已加入知识库，正在索引")


@router.delete("/{artifact_id}", summary="删除资源")
def delete_artifact(artifact_id: str, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    """软删除资源。"""
    if not ArtifactRepository(db).soft_delete_owned(artifact_id, str(user.user_id)):
        return error_response(message="资源不存在或无权限", code=404, status_code=404)
    return success_response(message="删除成功")
