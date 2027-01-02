"""KB chunk routes: list chunks (with tags and questions), list a parent chunk's children, edit a chunk."""

from __future__ import annotations

from typing import Optional

from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.db.engine import get_db
from core.foundation.infra.exceptions import AccessDeniedError, BadRequestError, ResourceNotFoundError
from core.foundation.infra.responses import paginated_response
from fastapi import APIRouter, Depends, Path, Query
from features.knowledge.api import kb_helpers
from features.knowledge.api.kb_operations import (
    list_local_chunk_children_response, list_local_chunks_response, update_local_chunk_response,
)
from features.knowledge.repository import KBRepository
from features.knowledge.request_models import UpdateChunkRequest
from features.knowledge.service import KBService
from sqlalchemy.orm import Session

router = APIRouter()

@router.get("/{kb_id}/chunks", summary="获取文档分块列表（含标签和问题）")
def list_chunks(
    kb_id: str = Path(..., description="KB space ID"),
    document_id: Optional[str] = Query(None, description="Filter by document ID"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """分页获取知识库分块列表，可按 document_id 过滤，返回每个分块的正文内容、标签与关联问题。空间所有者及公共库的可读用户可访问。"""
    kb_space = KBRepository(db).get_space(kb_id)
    if not kb_space:
        from features.knowledge.edition import is_enabled
        if not is_enabled():
            raise ResourceNotFoundError(resource_type="kb_space", resource_id=kb_id)
        from features.knowledge.edition import get_dataset_levels, list_document_chunks
        if kb_id not in get_dataset_levels(db, user.user_id, [kb_id]):
            raise AccessDeniedError(message="Access denied", reason="No access to this knowledge base")
        if not document_id:
            raise BadRequestError(message="External chunk listing requires document_id")
        result = list_document_chunks(kb_id, document_id, page=page, page_size=page_size)
        return paginated_response(
            items=result["items"],
            page=page,
            page_size=page_size,
            total_items=result["total"],
            message="Chunks retrieved successfully",
        )
    if not kb_helpers.can_read_space(db, kb_space, user.user_id):
        raise AccessDeniedError(message="Access denied", reason="Not the KB owner")
    return list_local_chunks_response(db, kb_id=kb_id, document_id=document_id, page=page, page_size=page_size)

@router.get("/{kb_id}/chunks/{chunk_id}/children", summary="获取父块下的子块列表")
def list_chunk_children(
    kb_id: str = Path(..., description="KB space ID"),
    chunk_id: str = Path(..., description="Parent chunk ID"),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """返回某父块在向量库里的子块（父子分块模式）。扁平模式无子块时返回空列表。仅空间可读者可访问。"""
    kb_space = KBRepository(db).get_space(kb_id)
    if not kb_space:
        raise ResourceNotFoundError(resource_type="kb_space", resource_id=kb_id)
    if not kb_helpers.can_read_space(db, kb_space, user.user_id):
        raise AccessDeniedError(message="Access denied", reason="Not the KB owner")
    return list_local_chunk_children_response(db, kb_id=kb_id, chunk_id=chunk_id)

@router.patch("/{kb_id}/chunks/{chunk_id}", summary="更新分块内容/标签/问题")
def update_chunk(
    kb_id: str = Path(..., description="KB space ID"),
    chunk_id: str = Path(..., description="Chunk ID"),
    request: UpdateChunkRequest = ...,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """更新指定分块的正文内容、标签和问题列表，并同步刷新其在向量库中的向量与索引。
    传入 ``content`` 时会对该分块重新向量化（dense + sparse）；仅改标签时只刷新稀疏/标签
    索引；问题始终单独重建问题向量行。仅空间所有者（admin 权限）可操作，系统托管知识库禁止
    编辑分块；仅传入的字段会被更新。"""
    kb_space = KBRepository(db).get_space(kb_id)
    if not kb_space:
        raise ResourceNotFoundError(resource_type="kb_space", resource_id=kb_id)
    kb_helpers.require_kb_write(db, kb_space, user.user_id, "admin")
    if KBService(db)._is_system_managed_space(kb_space):
        raise AccessDeniedError(message="Access denied", reason="System managed KB does not allow chunk edits")
    return update_local_chunk_response(db, kb_id=kb_id, chunk_id=chunk_id, user_id=user.user_id, request=request)
