from __future__ import annotations

import os
from typing import Optional

from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.db.engine import get_db
from core.foundation.infra.exceptions import AccessDeniedError, ResourceNotFoundError
from core.foundation.infra.responses import paginated_response, success_response
from fastapi import APIRouter, Depends, File, Form, Path, Query, UploadFile, status
from features.knowledge.api import kb_helpers
from features.knowledge.api.kb_operations import get_local_document_detail_response, upload_kb_document_response
from features.knowledge.repository import KBRepository
from sqlalchemy.orm import Session

router = APIRouter()

@router.post("/{kb_id}/documents", status_code=status.HTTP_201_CREATED, summary="上传文档到知识库")
def upload_document(
    kb_id: str = Path(..., description="KB space ID"),
    file: UploadFile = File(..., description="Document file to upload"),
    title: Optional[str] = Form(None, description="Document title (defaults to filename)"),
    metadata: Optional[str] = Form(None, description="Additional metadata as JSON string"),
    indexing_config: Optional[str] = Form(None, description="Indexing config as JSON string"),
    chunk_method: Optional[str] = Form(None, description="Chunking method override"),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """上传文档到指定知识库空间并异步建立索引。仅空间所有者可上传；个人知识库的单文件上限由权限配置的 personal_kb_upload_limit_mb 决定，公共知识库受 MAX_FILE_SIZE（200MB）限制，可选传入标题、元数据、索引配置及分块方法覆盖。上传成功后通过后台任务完成解析、分块与向量化，立即返回 indexing_status=processing。"""
    kb_space = KBRepository(db).get_space(kb_id)
    if not kb_space:
        raise ResourceNotFoundError(resource_type="kb_space", resource_id=kb_id)
    kb_helpers.require_kb_write(db, kb_space, user.user_id, "edit")
    return upload_kb_document_response(
        db,
        kb_space=kb_space,
        owner_user_id=user.user_id,
        file=file,
        title=title,
        metadata=metadata,
        indexing_config=indexing_config,
        chunk_method=chunk_method,
        enforce_private_quota=True,
        include_index_modes=True,
        wrap_permission_error=True,
    )

@router.get("/{kb_id}/documents", summary="获取知识库文档列表")
def list_documents(
    kb_id: str = Path(..., description="Local or external knowledge collection ID"),
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(20, ge=1, le=100, description="Items per page"),
    keyword: Optional[str] = Query(None, description="按标题/文件名搜索（全库范围，再分页）"),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """分页获取知识库文档；非本地 ID 交由当前版本的外部知识提供方处理。"""
    kb_repo = KBRepository(db)
    kb_space = kb_repo.get_space(kb_id)
    if not kb_space:
        from features.knowledge.edition import is_enabled, list_documents as list_external_documents
        if is_enabled():
            result = list_external_documents(kb_id, page=page, limit=page_size, keyword=keyword or "")
            response = paginated_response(
                items=result.get("items", []),
                page=result.get("page", page),
                page_size=result.get("page_size", page_size),
                total_items=result.get("total", 0),
                message="Documents retrieved successfully",
            )
            from features.knowledge.edition import count_document_statuses
            status_counts = count_document_statuses(kb_id, keyword=keyword or "", initial_result=result,)
            if status_counts is not None:
                response["data"]["status_counts"] = status_counts
            return response
        raise ResourceNotFoundError(resource_type="kb_space", resource_id=kb_id)
    if not kb_helpers.can_read_space(db, kb_space, user.user_id):
        raise AccessDeniedError(message="Access denied", reason="Only the KB space owner can list documents")
    documents, total = kb_repo.list_documents(kb_id, page, page_size, keyword=keyword)
    char_counts = kb_repo.document_char_counts([d.document_id for d in documents])
    items = [
        {
            "id": d.document_id,
            "title": d.title,
            "desc": d.filename,
            "filename": d.filename,
            "size": d.size_bytes,
            "mime_type": d.mime_type,
            "storage_key": d.storage_key,
            "uploaded_at": d.uploaded_at.isoformat(),
            "indexing_status": getattr(d, "indexing_status", "processing"),
            "indexing_error": (d.extra_data or {}).get("indexing_error"),
            "word_count": char_counts.get(d.document_id),
        }
        for d in documents
    ]
    response = paginated_response(
        items=items,
        page=page,
        page_size=page_size,
        total_items=total,
        message="Documents retrieved successfully",
    )
    response["data"]["status_counts"] = kb_repo.count_document_statuses(kb_id, keyword=keyword)
    return response

@router.get("/{kb_id}/documents/{document_id}", summary="获取知识库文档详情")
def get_document_detail(
    kb_id: str = Path(..., description="Local or external knowledge collection ID"),
    document_id: str = Path(..., description="Document ID"),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """获取文档详情；非本地 ID 交由当前版本的外部知识提供方处理。"""
    kb_space = KBRepository(db).get_space(kb_id)
    if not kb_space:
        from features.knowledge.edition import get_document_detail as get_external_detail, is_enabled
        if is_enabled():
            detail = get_external_detail(kb_id, document_id)
            return success_response(data=detail, message="Document detail retrieved successfully")
        raise ResourceNotFoundError(resource_type="kb_space", resource_id=kb_id)
    if not kb_helpers.can_read_space(db, kb_space, user.user_id):
        raise AccessDeniedError(message="Access denied", reason="Only the KB space owner can view document details")
    return get_local_document_detail_response(db, kb_id=kb_id, document_id=document_id)

# 原文预览只内联这些类型；其余（尤其 html/svg 这类可执行内容）一律按附件下发
_ORIGINAL_INLINE_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "doc": "application/msword",
    "xls": "application/vnd.ms-excel",
    "ppt": "application/vnd.ms-powerpoint",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "txt": "text/plain; charset=utf-8",
    "md": "text/plain; charset=utf-8",
    "csv": "text/plain; charset=utf-8",
}

@router.get("/{kb_id}/documents/{document_id}/original", summary="获取外接知识库文档的原始文件")
def get_document_original(
    kb_id: str = Path(..., description="External knowledge collection ID"),
    document_id: str = Path(..., description="Document ID"),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """代理外接知识库（目前为 WeKnora）的原文件下载，返回 Word / PDF 等原始二进制，
    供「内容预览」按原版式展示。仅对当前用户可见的数据集开放。"""
    from urllib.parse import quote
    from fastapi.responses import StreamingResponse
    from features.knowledge.edition import get_dataset_levels, is_enabled, open_original_document
    if KBRepository(db).get_space(kb_id) or not is_enabled():
        raise ResourceNotFoundError(resource_type="kb_original", resource_id=document_id)
    if kb_id not in get_dataset_levels(db, user.user_id, [kb_id]):
        raise AccessDeniedError(message="Access denied", reason="No access to this knowledge base")
    opened = open_original_document(kb_id, document_id)
    if not opened:
        raise ResourceNotFoundError(resource_type="kb_original", resource_id=document_id)
    resp = opened["response"]
    filename = opened["filename"]
    ext = (opened.get("file_type") or os.path.splitext(filename)[1].lstrip(".")).lower()
    media_type = _ORIGINAL_INLINE_TYPES.get(ext)
    disposition = "inline" if media_type else "attachment"

    def _stream():
        try:
            for chunk in resp.iter_content(chunk_size=64 * 1024):
                if chunk:
                    yield chunk
        finally:
            resp.close()
    headers = {
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(filename)}",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox",
        "Cache-Control": "private, max-age=300",
    }
    upstream_len = resp.headers.get("Content-Length")
    if upstream_len:
        headers["Content-Length"] = upstream_len
    return StreamingResponse(_stream(), media_type=media_type or "application/octet-stream", headers=headers)
