"""KB mutation routes: delete space, delete document, reindex document."""

from __future__ import annotations

from typing import Optional

from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.db.engine import get_db
from core.foundation.infra.exceptions import ResourceNotFoundError
from core.foundation.infra.responses import success_response
from fastapi import APIRouter, Depends, Path
from features.knowledge.api import kb_helpers
from features.knowledge.api.kb_operations import reindex_kb_document_response
from features.knowledge.repository import KBRepository
from features.knowledge.request_models import ReindexRequest
from features.knowledge.service import KBService
from sqlalchemy.orm import Session

router = APIRouter()

@router.delete("/{kb_id}", summary="删除知识库空间")
def delete_kb_space(
    kb_id: str = Path(..., description="KB space ID"),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """删除指定知识库空间（软删除）：空间标记为已删除，之后不再出现在列表和检索中；其文档与分块保留不动，向量数据随即清除，目前没有恢复接口。需要空间的管理权限；系统托管空间不能删除；空间不存在或无权访问时返回 404。"""
    deleted = KBService(db).delete_space(kb_id, user.user_id)
    if not deleted:
        raise ResourceNotFoundError(resource_type="kb_space", resource_id=kb_id)
    return success_response(data=None, message="Knowledge base deleted successfully")

@router.delete("/{kb_id}/documents/{document_id}", summary="删除知识库文档")
def delete_kb_document(
    kb_id: str = Path(..., description="KB space ID"),
    document_id: str = Path(..., description="Document ID"),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """从知识库空间删除指定文档及其分块与向量数据。仅文档所属空间的所有者可操作；文档不存在或无权访问时返回 404。此操作不可恢复。"""
    deleted = KBService(db).delete_document(document_id, user.user_id)
    if not deleted:
        raise ResourceNotFoundError(resource_type="kb_document", resource_id=document_id)
    return success_response(data=None, message="Document deleted successfully")

@router.post("/{kb_id}/documents/{document_id}/reindex", summary="重新索引文档")
def reindex_document(
    kb_id: str = Path(..., description="KB space ID"),
    document_id: str = Path(..., description="Document ID"),
    request: Optional[ReindexRequest] = None,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """对指定文档重新建立索引。会先清除该文档的旧分块及向量数据，再从存储重新下载原文，按可选的索引配置与分块方法异步重新解析、分块、向量化。仅空间所有者可操作，立即返回 indexing_status=processing。"""
    kb_space = KBRepository(db).get_space(kb_id)
    if not kb_space:
        raise ResourceNotFoundError(resource_type="kb_space", resource_id=kb_id)
    kb_helpers.require_kb_write(db, kb_space, user.user_id, "edit")
    return reindex_kb_document_response(
        db,
        kb_space=kb_space,
        document_id=document_id,
        user_id=user.user_id,
        request=request,
        purge_assets=True,
        include_index_modes=True,
    )
