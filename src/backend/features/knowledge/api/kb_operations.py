"""Shared KB document, chunk, preview, reindex, and wiki operations."""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Optional

from core.foundation.config.environment import deployment_environment
from core.foundation.db.paging import apply_page
from core.workspace.files.content.file_validation import validate_kb_file
from core.workspace.files.storage import generate_storage_key, get_storage
from core.foundation.infra.exceptions import AccessDeniedError, BadRequestError, FileTooLargeError, ResourceNotFoundError, ServiceUnavailableError, StorageError
from core.foundation.infra.responses import created_response, paginated_response, success_response
from fastapi import UploadFile
from fastapi.concurrency import run_in_threadpool
from features.knowledge import index_queue
from features.knowledge.api import kb_helpers
from features.knowledge.kb_assets import delete_stored_files, drop_document_assets
from features.knowledge.models import KBChunk, KBDocument
from features.knowledge.repository import KBRepository
from features.knowledge.request_models import PolishKBDescriptionRequest, ReindexRequest, UpdateChunkRequest
from features.knowledge.service import KBService
from features.knowledge.wiki.config import index_modes_of, rag_enabled, resolve_wiki_config
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)
_MAX_FILE_SIZE = 200 * 1024 * 1024
_MAX_PREVIEW_SIZE = 20 * 1024 * 1024

def _require_document(db: Session, kb_id: str, document_id: str) -> KBDocument:
    document = KBRepository(db).get_document(document_id)
    if not document or document.kb_id != kb_id:
        raise ResourceNotFoundError(resource_type="kb_document", resource_id=document_id)
    return document

def _live_chunks(db: Session, kb_id: str):
    """Chunks of documents that still exist; documents deleted by older versions kept their chunk rows."""
    return (
        db.query(KBChunk)
        .join(KBDocument, KBDocument.document_id == KBChunk.document_id)
        .filter(KBChunk.kb_id == kb_id, KBDocument.deleted_at.is_(None))
    )

def _require_chunk(db: Session, kb_id: str, chunk_id: str) -> KBChunk:
    chunk = _live_chunks(db, kb_id).filter(KBChunk.chunk_id == chunk_id).first()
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
    # 一个作业只放一批文档：调用上限、内存和失败重试都以作业为单位，整库塞进一个作业时
    # 上限会在抽取阶段用光，一页都写不出来
    size = resolve_wiki_config(KBRepository(db).get_space(kb_id)).batch_size
    jobs = [enqueue_ingest(db, kb_id, document_ids[i:i + size]) for i in range(0, len(document_ids), size)]
    return success_response(
        data={"job_id": jobs[0].job_id if jobs[0] else "", "documents": len(document_ids)},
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
        from core.models.retrieval.embedding import embed_batch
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
    # 先把参数看完再存文件：参数不对时不留下没人认领的文件，也不留下已建好的文档
    _parse_json_field(metadata, "metadata")
    upload_indexing_config = _parse_json_field(indexing_config, "indexing_config")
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
            chunk_method=chunk_method,
            indexing_config=upload_indexing_config,
            index_modes=index_modes_of(kb_space) if include_index_modes else None,
        )
    except Exception as exc:
        db.rollback()
        delete_stored_files([storage_key])
        if wrap_permission_error and isinstance(exc, PermissionError):
            raise AccessDeniedError(message="Access denied", reason=str(exc))
        raise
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
    db.commit()
    # 先清向量，再在一次提交里删旧分块并入队：一旦能被认领，这边就不再动它的任何东西
    try:
        from features.knowledge.vector_indexing import delete_document_vectors
        delete_document_vectors(document_id, kb_id)
    except Exception as exc:
        logger.warning("Milvus cleanup failed for reindex of %s: %s", document_id, exc)
    db.query(KBChunk).filter(KBChunk.document_id == document_id).delete(synchronize_session=False)
    asset_keys = drop_document_assets(db, document_id) if purge_assets else []
    explicit_cfg = request.indexing_config.model_dump() if request and request.indexing_config else None
    index_queue.enqueue(
        db,
        document,
        user_id=user_id,
        chunk_method=(request.chunk_method if request and request.chunk_method else None) or kb_space.chunk_method or "semantic",
        indexing_config=_space_indexing_config(kb_space, explicit_cfg),
        index_modes=index_modes_of(kb_space) if include_index_modes else None,
    )
    delete_stored_files(asset_keys)
    return success_response(
        data={"document_id": document_id, "indexing_status": "processing"},
        message="Document re-indexing started",
    )

def list_local_chunks_response(db: Session, *, kb_id: str, document_id: Optional[str], page: int, page_size: int):
    query = _live_chunks(db, kb_id)
    if document_id:
        query = query.filter(KBChunk.document_id == document_id)
    total = query.count()
    chunks = apply_page(query.order_by(KBChunk.document_id, KBChunk.chunk_index, KBChunk.chunk_id), page=page, page_size=page_size).all()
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
    chunk = _require_chunk(db, kb_id, chunk_id)
    space = KBRepository(db).get_space(kb_id)
    document = _require_document(db, kb_id, chunk.document_id)
    content = chunk.content
    if request.content is not None:
        content = request.content.strip()
        if not content:
            raise BadRequestError(message="分块内容不能为空", data={"field": "content"})
    tags = request.tags if request.tags is not None else chunk.tags
    questions = request.questions if request.questions is not None else chunk.questions
    # 写向量要等模型和向量库，先结束读事务
    db.commit()
    if rag_enabled(space):
        # 先更新向量再存库：向量没更新成功就整个报错，不让列表里的内容和检索到的对不上。
        # 向量行记在库主名下，私有库是按库主检索的。
        try:
            _write_chunk_vectors(
                chunk, space.user_id, document.title, content, tags or [], questions or [], request
            )
        except Exception as exc:
            logger.error("Milvus re-index failed for chunk %s: %s", chunk_id, exc, exc_info=True)
            raise ServiceUnavailableError("分块没有保存：检索索引更新失败，请稍后重试") from exc
    current = _live_chunks(db, kb_id).filter(KBChunk.chunk_id == chunk_id).with_for_update(of=KBChunk).first()
    if current is None:
        db.rollback()
        # 写向量期间文档被重新索引或删除：撤回刚写的行
        KBService._purge_vectors("delete_by_chunk", chunk_id, kb_id)
        raise ResourceNotFoundError(resource_type="kb_chunk", resource_id=chunk_id)
    current.content = content
    if request.tags is not None:
        current.tags = tags
    if request.questions is not None:
        current.questions = questions
    db.commit()
    return success_response(
        data={"chunk_id": chunk_id, "content": content, "tags": current.tags, "questions": current.questions},
        message="Chunk updated successfully",
    )

def _write_chunk_vectors(chunk, owner_id: str, title: str, content: str, tags, questions, request) -> None:
    from features.knowledge.vector_indexing import reindex_chunk_content, reindex_chunk_tags, upsert_question_rows
    place = {
        "user_id": owner_id,
        "kb_id": chunk.kb_id,
        "document_id": chunk.document_id,
        "title": title,
        "chunk_index": chunk.chunk_index,
    }
    if request.content is not None:
        reindex_chunk_content(chunk_id=chunk.chunk_id, content=content, tags=tags, **place)
    elif request.tags is not None:
        reindex_chunk_tags(chunk.chunk_id, content, tags)
    if request.questions is not None:
        upsert_question_rows(parent_chunk_id=chunk.chunk_id, questions=questions, **place)
