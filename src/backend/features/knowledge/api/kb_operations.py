"""Shared KB document, chunk, preview, reindex, and wiki operations."""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Optional

from core.config.environment import deployment_environment
from core.db.paging import apply_page
from core.files.content.file_validation import validate_kb_file
from core.files.storage import generate_storage_key, get_storage
from core.infra.exceptions import AccessDeniedError, BadRequestError, FileTooLargeError, ResourceNotFoundError, StorageError
from core.infra.responses import created_response, paginated_response, success_response
from fastapi import UploadFile
from fastapi.concurrency import run_in_threadpool
from features.knowledge.api import kb_helpers
from features.knowledge.models import KBChunk, KBDocument
from features.knowledge.repository import KBRepository
from features.knowledge.request_models import PolishKBDescriptionRequest, ReindexRequest, UpdateChunkRequest
from features.knowledge.service import KBService
from features.knowledge.wiki.config import index_modes_of
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)
_MAX_FILE_SIZE = 200 * 1024 * 1024
_MAX_PREVIEW_SIZE = 20 * 1024 * 1024

def _require_document(db: Session, kb_id: str, document_id: str) -> KBDocument:
    document = KBRepository(db).get_document(document_id)
    if not document or document.kb_id != kb_id:
        raise ResourceNotFoundError(resource_type="kb_document", resource_id=document_id)
    return document

def _require_chunk(db: Session, kb_id: str, chunk_id: str) -> KBChunk:
    chunk = db.query(KBChunk).filter(KBChunk.chunk_id == chunk_id, KBChunk.kb_id == kb_id).first()
    if not chunk:
        raise ResourceNotFoundError(resource_type="kb_chunk", resource_id=chunk_id)
    return chunk

def _space_indexing_config(kb_space, explicit=None):
    if explicit:
        return explicit
    extra = kb_space.extra_data if isinstance(kb_space.extra_data, dict) else {}
    return extra.get("indexing_config")

def _parse_json_field(raw: Optional[str], field: str):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raise BadRequestError(message=f"Invalid {field} JSON", data={"field": field})

async def polish_description_response(request: PolishKBDescriptionRequest, *, message: str):
    name = request.name.strip()
    if not name:
        raise BadRequestError(message="Knowledge base name is required", data={"field": "name"})
    polished = await kb_helpers.generate_kb_description(name, (request.description or "").strip())
    return success_response(data={"description": polished}, message=message)

def enqueue_wiki_rebuild_response(db: Session, *, kb_id: str):
    from features.knowledge.wiki.jobs import enqueue_ingest
    from features.knowledge.wiki_router import local_wiki_enabled
    if not local_wiki_enabled(kb_id):
        raise BadRequestError("该知识库未开启 Wiki 索引模式")
    document_ids = [
        row.document_id
        for row in db.query(KBDocument.document_id).filter(
            KBDocument.kb_id == kb_id,
            KBDocument.deleted_at.is_(None),
            KBDocument.indexing_status == "completed",
        ).all()
    ]
    if not document_ids:
        raise BadRequestError("该知识库还没有索引完成的文档")
    job = enqueue_ingest(db, kb_id, document_ids)
    return success_response(
        data={"job_id": job.job_id if job else "", "documents": len(document_ids)},
        message="Wiki rebuild enqueued",
    )

async def preview_chunks_response(
    *,
    file: UploadFile,
    chunk_method: str,
    parent_chunk_size: int,
    child_chunk_size: int,
    overlap_tokens: int,
    parent_child_indexing: bool,
    separators: Optional[str],
    child_separators: Optional[str],
):
    content = await file.read()
    if len(content) > _MAX_PREVIEW_SIZE:
        raise FileTooLargeError(max_size=_MAX_PREVIEW_SIZE, actual_size=len(content))
    if not content:
        raise BadRequestError(message="File is empty", data={"filename": file.filename})
    if not file.filename:
        raise BadRequestError(message="Filename is required", data={"field": "file"})
    _, mime_type = validate_kb_file(file.filename, content)
    from features.knowledge.kb_parser import parse_and_chunk_rich
    from features.knowledge.parser_chunks import parse_separators_form
    from features.knowledge.parser_tokens import count_tokens as _count_tokens
    embed_fn = None
    if chunk_method == "embedding_semantic":
        from core.models.embedding import embed_batch
        embed_fn = embed_batch
    parent_chunks, _ = await run_in_threadpool(
        parse_and_chunk_rich,
        content,
        mime_type,
        chunk_method=chunk_method,
        parent_size=parent_chunk_size,
        child_size=child_chunk_size,
        overlap=overlap_tokens,
        embed_fn=embed_fn,
        separators=parse_separators_form(separators),
        child_separators=parse_separators_form(child_separators),
        with_assets=False,
    )
    total_children = sum(len(pc.children) for pc in parent_chunks) if parent_child_indexing else 0
    chunks_preview = [
        {
            "index": idx,
            "content": pc.content,
            "token_count": _count_tokens(pc.content),
            "children_count": len(pc.children) if parent_child_indexing else 0,
            "children_preview": [
                {"index": c.index, "content": c.content[:200] + ("..." if len(c.content) > 200 else "")}
                for c in pc.children[:5]
            ] if parent_child_indexing else [],
        }
        for idx, pc in enumerate(parent_chunks)
    ]
    return success_response(
        data={"total_chunks": len(parent_chunks), "total_children": total_children, "chunks": chunks_preview},
        message="Chunk preview generated successfully",
    )

def upload_kb_document_response(
    db: Session,
    *,
    kb_space,
    owner_user_id: str,
    file: UploadFile,
    title: Optional[str],
    metadata: Optional[str],
    indexing_config: Optional[str],
    chunk_method: Optional[str],
    enforce_private_quota: bool = False,
    include_index_modes: bool = True,
    wrap_permission_error: bool = False,
):
    if not file.filename:
        raise BadRequestError(message="Filename is required", data={"field": "file"})
    content = file.file.read()
    file_size = len(content)
    if (not enforce_private_quota or kb_space.visibility != "private") and file_size > _MAX_FILE_SIZE:
        raise FileTooLargeError(max_size=_MAX_FILE_SIZE, actual_size=file_size)
    if file_size == 0:
        raise BadRequestError(message="File is empty", data={"filename": file.filename})
    if enforce_private_quota:
        from features.knowledge.quota import enforce_private_kb_upload
        enforce_private_kb_upload(db, kb_space, file_size)
    _, mime_type = validate_kb_file(file.filename, content)
    checksum = hashlib.sha256(content).hexdigest()
    storage_key = generate_storage_key(
        env=deployment_environment(), user_id=owner_user_id, category="kb_documents", filename=file.filename
    )
    try:
        get_storage().upload_bytes(content, storage_key)
        logger.info("Document uploaded to storage: %s", storage_key)
    except StorageError as exc:
        logger.error("Failed to upload document to storage: %s", exc)
        raise StorageError(operation="upload", error=f"Failed to upload document: {exc.data.get('error', str(exc))}")
    _parse_json_field(metadata, "metadata")
    try:
        document = KBService(db).upload_document(
            kb_id=kb_space.kb_id,
            user_id=owner_user_id,
            title=title or file.filename,
            filename=file.filename,
            size_bytes=file_size,
            mime_type=mime_type,
            storage_key=storage_key,
            checksum=checksum,
        )
    except PermissionError as exc:
        if wrap_permission_error:
            raise AccessDeniedError(message="Access denied", reason=str(exc))
        raise
    upload_indexing_config = _parse_json_field(indexing_config, "indexing_config")
    kb_helpers.enqueue_document_indexing(
        db,
        document_id=document["document_id"],
        user_id=owner_user_id,
        chunk_method=chunk_method or kb_space.chunk_method or "semantic",
        indexing_config=_space_indexing_config(kb_space, upload_indexing_config),
        index_modes=index_modes_of(kb_space) if include_index_modes else None,
    )
    return created_response(
        data={**document, "indexing_status": "processing"},
        message="Document uploaded successfully. Indexing in progress.",
    )

def get_local_document_detail_response(db: Session, *, kb_id: str, document_id: str):
    document = _require_document(db, kb_id, document_id)
    chunks = (
        db.query(KBChunk)
        .filter(KBChunk.document_id == document_id, KBChunk.kb_id == kb_id)
        .order_by(KBChunk.chunk_index)
        .all()
    )
    return success_response(
        data={
            "id": document.document_id,
            "title": document.title,
            "desc": document.filename,
            "filename": document.filename,
            "mime_type": document.mime_type,
            "uploaded_at": document.uploaded_at.isoformat() if document.uploaded_at else "",
            "content": "\n\n".join(c.content for c in chunks) if chunks else "",
        },
        message="Document detail retrieved successfully",
    )

def reindex_kb_document_response(
    db: Session,
    *,
    kb_space,
    document_id: str,
    user_id: str,
    request: Optional[ReindexRequest],
    purge_assets: bool = True,
    include_index_modes: bool = True,
):
    kb_id = kb_space.kb_id
    document = _require_document(db, kb_id, document_id)
    db.query(KBChunk).filter(KBChunk.document_id == document_id, KBChunk.kb_id == kb_id).delete()
    document.indexing_status = "processing"
    db.commit()
    if purge_assets:
        try:
            from features.knowledge.kb_assets import purge_document_assets
            purge_document_assets(db, document_id)
        except Exception as exc:
            logger.warning("Asset cleanup failed for reindex of %s: %s", document_id, exc)
    try:
        from features.knowledge.vector_indexing import delete_document_vectors
        delete_document_vectors(document_id, kb_id)
    except Exception as exc:
        logger.warning("Milvus cleanup failed for reindex of %s: %s", document_id, exc)
    explicit_cfg = request.indexing_config.model_dump() if request and request.indexing_config else None
    kb_helpers.enqueue_document_indexing(
        db,
        document_id=document_id,
        user_id=user_id,
        chunk_method=(request.chunk_method if request and request.chunk_method else None) or kb_space.chunk_method or "semantic",
        indexing_config=_space_indexing_config(kb_space, explicit_cfg),
        index_modes=index_modes_of(kb_space) if include_index_modes else None,
    )
    return success_response(
        data={"document_id": document_id, "indexing_status": "processing"},
        message="Document re-indexing started",
    )

def list_local_chunks_response(db: Session, *, kb_id: str, document_id: Optional[str], page: int, page_size: int):
    query = db.query(KBChunk).filter(KBChunk.kb_id == kb_id)
    if document_id:
        query = query.filter(KBChunk.document_id == document_id)
    total = query.count()
    chunks = apply_page(query.order_by(KBChunk.chunk_index), page=page, page_size=page_size).all()
    items = [
        {
            "chunk_id": c.chunk_id,
            "document_id": c.document_id,
            "chunk_index": c.chunk_index,
            "content": c.content,
            "tags": c.tags or [],
            "questions": c.questions or [],
        }
        for c in chunks
    ]
    return paginated_response(items=items, page=page, page_size=page_size, total_items=total)

def list_local_chunk_children_response(db: Session, *, kb_id: str, chunk_id: str):
    _require_chunk(db, kb_id, chunk_id)
    from features.knowledge.vector_indexing import get_children_for_parent
    children = get_children_for_parent(chunk_id, kb_id)
    return success_response(data={"children": children, "count": len(children)}, message="Chunk children retrieved successfully")

def update_local_chunk_response(db: Session, *, kb_id: str, chunk_id: str, user_id: str, request: UpdateChunkRequest):
    from features.knowledge.vector_indexing import reindex_chunk_content, reindex_chunk_tags, upsert_question_rows
    chunk = _require_chunk(db, kb_id, chunk_id)
    content_changed = request.content is not None
    if content_changed:
        new_content = request.content.strip()
        if not new_content:
            raise BadRequestError(message="分块内容不能为空", data={"field": "content"})
        chunk.content = new_content
    if request.tags is not None:
        chunk.tags = request.tags
    if request.questions is not None:
        chunk.questions = request.questions
    db.commit()
    db.refresh(chunk)
    try:
        doc = db.query(KBDocument).filter_by(document_id=chunk.document_id).first()
        doc_title = doc.title if doc else ""
        if content_changed:
            reindex_chunk_content(
                chunk_id=chunk_id,
                content=chunk.content,
                tags=chunk.tags or [],
                user_id=user_id,
                kb_id=kb_id,
                document_id=chunk.document_id,
                title=doc_title,
                chunk_index=chunk.chunk_index,
            )
        elif request.tags is not None:
            reindex_chunk_tags(chunk_id, chunk.content, chunk.tags)
        if request.questions is not None:
            upsert_question_rows(
                parent_chunk_id=chunk_id,
                questions=chunk.questions,
                user_id=user_id,
                kb_id=kb_id,
                document_id=chunk.document_id,
                title=doc_title,
                chunk_index=chunk.chunk_index,
            )
    except Exception as exc:
        logger.warning("Milvus re-index failed for chunk %s: %s", chunk_id, exc)
    return success_response(
        data={"chunk_id": chunk.chunk_id, "content": chunk.content, "tags": chunk.tags, "questions": chunk.questions},
        message="Chunk updated successfully",
    )
