"""LLM Wiki / 概念图谱路由（v1），统一服务自建库与外接库。"""

import logging

from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.db.engine import get_db
from core.foundation.db.threads import run_db
from core.foundation.infra.exceptions import (
    AccessDeniedError,
    BadRequestError,
    ResourceNotFoundError,
)
from core.foundation.infra.responses import success_response
from fastapi import APIRouter, Depends, Path, Query
from features.knowledge.constants import MAX_GRAPH_NODES
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/catalog/kb", tags=["Knowledge Base Wiki"])
MAX_PAGE_SIZE = 200

def _assert_readable(db: Session, user_id: str, kb_id: str) -> None:
    from features.knowledge.wiki_router import is_local_kb
    if not is_local_kb(kb_id):
        return
    from features.knowledge.edition import resolve_local_kb_level
    if resolve_local_kb_level(db, user_id, kb_id) == "none":
        raise AccessDeniedError(message="Access denied", reason="无权访问该知识库")

def resolve_wiki(
    kb_id: str = Path(..., description="知识库 ID"),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from features.knowledge.wiki_router import wiki_module_for
    _assert_readable(db, user.user_id, kb_id)
    module = wiki_module_for(kb_id)
    if module is None:
        raise ResourceNotFoundError(resource_type="kb_wiki", resource_id=kb_id)
    return module

async def _run_wiki(action: str, fn, *args, **kwargs):
    try:
        return await run_db(fn, *args, **kwargs)
    except ResourceNotFoundError:
        raise
    except Exception as exc:
        logger.warning("知识库 Wiki %s 失败: %s", action, exc)
        raise BadRequestError(f"知识库 Wiki 服务暂不可用（{action}）")

@router.get("/wiki/capability", summary="平台是否存在可用的 Wiki 知识库")
def wiki_capability(user: UserContext = Depends(get_current_user)):
    from features.knowledge.wiki_router import supports_wiki
    try:
        from features.knowledge.edition import get_provider_name
        provider = get_provider_name()
    except Exception:  # noqa: BLE001
        provider = ""
    return success_response(
        data={"provider": provider, "supports_wiki": supports_wiki()},
        message="Wiki capability resolved",
    )

@router.get("/{kb_id}/wiki/capability", summary="指定知识库是否具备 Wiki 能力")
def wiki_capability_for_kb(
    kb_id: str = Path(..., description="知识库 ID"),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from features.knowledge.wiki_router import is_local_kb, supports_wiki
    try:
        _assert_readable(db, user.user_id, kb_id)
    except AccessDeniedError:
        return success_response(
            data={"kb_id": kb_id, "supports_wiki": False, "generating": False},
            message="Wiki capability resolved",
        )
    enabled = supports_wiki(kb_id)
    data = {"kb_id": kb_id, "supports_wiki": enabled, "generating": False}
    if enabled and is_local_kb(kb_id):
        from features.knowledge.wiki.jobs import kb_job_summary
        data.update(kb_job_summary(db, kb_id))
    return success_response(data=data, message="Wiki capability resolved")

@router.get("/{kb_id}/wiki/stats", summary="Wiki 规模统计")
async def wiki_stats(kb_id: str = Path(..., description="知识库 ID"), wiki=Depends(resolve_wiki)):
    data = await _run_wiki("统计", wiki.wiki_stats, kb_id)
    return success_response(data=data, message="Wiki stats retrieved")

@router.get("/{kb_id}/wiki/pages", summary="分页列出 Wiki 页面")
async def wiki_pages(
    kb_id: str = Path(..., description="知识库 ID"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=MAX_PAGE_SIZE),
    page_type: str = Query("", description="页面类型，逗号分隔多选：entity,concept,synthesis,comparison,summary"),
    category_path: str = Query("", description="目录路径，把范围收窄到某个目录节点"),
    category_depth: int = Query(0, ge=0, le=10, description="目录层级，与 category_path 配对"),
    wiki=Depends(resolve_wiki),
):
    data = await _run_wiki(
        "页面列表",
        wiki.wiki_list_pages,
        kb_id,
        page=page,
        page_size=page_size,
        page_type=page_type,
        category_path=category_path,
        category_depth=category_depth,
    )
    return success_response(data=data, message="Wiki pages retrieved")

@router.get("/{kb_id}/wiki/folders", summary="Wiki 目录树的某一层")
async def wiki_folders(
    kb_id: str = Path(..., description="知识库 ID"),
    parent_id: str = Query("", description="父目录 ID，留空取根层"),
    page_types: str = Query("", description="只统计这些类型的页面，逗号分隔"),
    wiki=Depends(resolve_wiki),
):
    data = await _run_wiki("目录", wiki.wiki_folders, kb_id, parent_id=parent_id, page_types=page_types)
    return success_response(data=data, message="Wiki folders retrieved")

@router.get("/{kb_id}/wiki/index", summary="Wiki 索引总览")
async def wiki_index(
    kb_id: str = Path(..., description="知识库 ID"),
    limit: int = Query(20, ge=1, le=100, description="每个分组返回多少条"),
    types: str = Query("", description="只取这些类型的分组，逗号分隔"),
    wiki=Depends(resolve_wiki),
):
    data = await _run_wiki("索引", wiki.wiki_index, kb_id, limit=limit, types=types)
    return success_response(data=data, message="Wiki index retrieved")

@router.get("/{kb_id}/wiki/search", summary="检索 Wiki 页面")
async def wiki_search(
    kb_id: str = Path(..., description="知识库 ID"),
    q: str = Query(..., min_length=1, description="检索词，支持交替写法如 资质|牌照"),
    limit: int = Query(10, ge=1, le=50),
    wiki=Depends(resolve_wiki),
):
    data = await _run_wiki("检索", wiki.wiki_search, kb_id, q, limit=limit)
    return success_response(data=data, message="Wiki search completed")

@router.get("/{kb_id}/wiki/graph", summary="概念图谱")
async def wiki_graph(
    kb_id: str = Path(..., description="知识库 ID"),
    mode: str = Query("overview", description="overview（全局概览）/ ego（以 center 展开）"),
    center: str = Query("", description="mode=ego 时的中心节点 slug"),
    depth: int = Query(1, ge=1, le=3),
    limit: int = Query(60, ge=1, le=MAX_GRAPH_NODES),
    types: str = Query("", description="逗号分隔的页面类型过滤"),
    wiki=Depends(resolve_wiki),
):
    if mode not in ("overview", "ego"):
        raise BadRequestError("mode 只能是 overview 或 ego")
    if mode == "ego" and not center.strip():
        raise BadRequestError("mode=ego 时必须提供 center")
    data = await _run_wiki(
        "图谱", wiki.wiki_graph, kb_id, mode=mode, center=center.strip(), depth=depth, limit=limit, types=types
    )
    return success_response(data=data, message="Wiki graph retrieved")

@router.get("/{kb_id}/wiki/page/{slug:path}", summary="读取单个 Wiki 页面")
async def wiki_page(
    kb_id: str = Path(..., description="知识库 ID"),
    slug: str = Path(..., description="页面 slug，形如 entity/foo-bar"),
    wiki=Depends(resolve_wiki),
):
    data = await _run_wiki("读页", wiki.wiki_read_page, kb_id, slug)
    if not data:
        raise ResourceNotFoundError(resource_type="wiki_page", resource_id=slug)
    return success_response(data=data, message="Wiki page retrieved")

@router.get("/{kb_id}/wiki/source/{slug:path}", summary="顺血缘取回该 Wiki 页对应的原文分块")
async def wiki_source(
    kb_id: str = Path(..., description="知识库 ID"),
    slug: str = Path(..., description="页面 slug"),
    max_chunks: int = Query(6, ge=1, le=20),
    wiki=Depends(resolve_wiki),
):
    data = await _run_wiki("原文回溯", wiki.wiki_source_chunks, kb_id, slug, max_chunks=max_chunks)
    if not data.get("page"):
        raise ResourceNotFoundError(resource_type="wiki_page", resource_id=slug)
    return success_response(data=data, message="Wiki source chunks retrieved")

@router.post("/{kb_id}/wiki/rebuild", summary="重新生成该知识库的 Wiki")
def wiki_rebuild(
    kb_id: str = Path(..., description="知识库 ID"),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from features.knowledge.api.kb_operations import enqueue_wiki_rebuild_response
    from features.knowledge.edition import has_kb_permission, resolve_local_kb_level
    from features.knowledge.wiki_router import is_local_kb
    if not is_local_kb(kb_id):
        raise BadRequestError("只有自建知识库支持重新生成 Wiki")
    if not has_kb_permission(resolve_local_kb_level(db, user.user_id, kb_id), "edit"):
        raise AccessDeniedError(message="Access denied", reason="需要知识库编辑权限")
    return enqueue_wiki_rebuild_response(db, kb_id=kb_id)
