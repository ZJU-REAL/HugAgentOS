from __future__ import annotations

import logging
from typing import Optional

from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.db.engine import get_db
from core.foundation.infra.exceptions import ResourceNotFoundError
from core.workspace.files.storage import get_storage
from fastapi import APIRouter, Depends, File, Form, Path, UploadFile
from features.knowledge.api import kb_helpers
from features.knowledge.api.kb_operations import preview_chunks_response
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)
router = APIRouter()

@router.get("/assets/{asset_id}", summary="读取知识库媒体资产")
def get_kb_asset(
    asset_id: str = Path(..., description="Asset ID"),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """按 ID 读取知识库中的媒体资产（版面解析切出的图片等）原始字节。
    资产的可见性完全跟随所属知识库空间：能读该库才能读它的图。图片链接会出现在分块正文
    与检索结果里，故按 ID 直取，不经过库/文档路径。
    """
    from fastapi.responses import Response
    from features.knowledge.models import KBAsset, KBDocument
    from features.knowledge.repository import KBRepository
    asset = (
        db.query(KBAsset)
        .join(KBDocument, KBDocument.document_id == KBAsset.document_id)
        .filter(KBAsset.asset_id == asset_id, KBDocument.deleted_at.is_(None))
        .first()
    )
    if not asset:
        raise ResourceNotFoundError(resource_type="kb_asset", resource_id=asset_id)
    kb_space = KBRepository(db).get_space(asset.kb_id)
    if not kb_space or not kb_helpers.can_read_space(db, kb_space, user.user_id):
        # Same shape as a missing asset: an unauthorised caller must not be able to
        # probe which asset ids exist.
        raise ResourceNotFoundError(resource_type="kb_asset", resource_id=asset_id)
    try:
        data = get_storage().download_bytes(asset.storage_key)
    except Exception as exc:
        logger.warning("Asset %s read failed: %s", asset_id, exc)
        raise ResourceNotFoundError(resource_type="kb_asset", resource_id=asset_id)
    return Response(
        content=data,
        media_type=asset.mime_type or "application/octet-stream",
        headers={"Cache-Control": "private, max-age=86400"},
    )

@router.post("/preview-chunks", summary="预览文档分块效果")
async def preview_chunks(
    file: UploadFile = File(..., description="Document file to preview"),
    chunk_method: str = Form(
        "structured", description="Chunking method: structured|recursive|embedding_semantic|laws|qa"
    ),
    parent_chunk_size: int = Form(1024, description="Parent chunk size in tokens"),
    child_chunk_size: int = Form(128, description="Child chunk size in tokens"),
    overlap_tokens: int = Form(20, description="Overlap between child chunks"),
    parent_child_indexing: bool = Form(
        True, description="Enable parent-child indexing; False = flat chunks only"
    ),
    separators: Optional[str] = Form(
        None, description="父分块分隔符，JSON 数组字符串；为空用默认层级"
    ),
    child_separators: Optional[str] = Form(
        None, description="子分块分隔符，JSON 数组字符串；为空走定长滑窗"
    ),
    user: UserContext = Depends(get_current_user),
):
    """预览文档的分块效果，不落库、不写入向量库。上传文件并按指定分块方法（structured/recursive/embedding_semantic/laws/qa）与父子分块参数解析，返回父块及其子块预览，用于创建知识库前调参。文件大小受 MAX_PREVIEW_SIZE（20MB）限制。"""
    return await preview_chunks_response(
        file=file,
        chunk_method=chunk_method,
        parent_chunk_size=parent_chunk_size,
        child_chunk_size=child_chunk_size,
        overlap_tokens=overlap_tokens,
        parent_child_indexing=parent_child_indexing,
        separators=separators,
        child_separators=child_separators,
    )
