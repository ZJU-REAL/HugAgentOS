from __future__ import annotations
from typing import Any, Dict, List, Sequence
from features.knowledge.models import KBDocument, KBWikiPage
from features.knowledge.constants import WIKI_PAGE_TYPE_LABELS
from sqlalchemy.orm import Session, defer

def split_types(raw: str) -> List[str]:
    return [t.strip() for t in str(raw or "").split(",") if t.strip()]

def slim_page(page: KBWikiPage, *, with_content: bool = False) -> Dict[str, Any]:
    """页面 → 精简结构。"""
    item: Dict[str, Any] = {
        "slug": page.slug,
        "title": page.title,
        "page_type": page.page_type,
        "type_label": WIKI_PAGE_TYPE_LABELS.get(page.page_type or "", ""),
        "summary": page.summary or "",
        "aliases": list(page.aliases or []),
        "category_path": list(page.category_path or []),
        "wiki_path": page.wiki_path or "",
        "out_links": list(page.out_links or []),
        "in_links": list(page.in_links or []),
        "source_refs": list(page.source_refs or []),
        "chunk_refs": list(page.chunk_refs or []),
        "updated_at": page.updated_at.isoformat() if page.updated_at else None,
    }
    if with_content:
        item["content"] = page.content or ""
    return item

def base_query(db: Session, kb_id: str):
    return db.query(KBWikiPage).filter(KBWikiPage.kb_id == kb_id, KBWikiPage.deleted_at.is_(None))

def slim_query(db: Session, kb_id: str):
    """:func:`base_query` 不取正文——最大的一列，列表、搜索结果和索引都用不到。"""
    return base_query(db, kb_id).options(defer(KBWikiPage.content))

def document_titles(db: Session, kb_id: str, document_ids: Sequence[str]) -> Dict[str, str]:
    ids = [d for d in dict.fromkeys(document_ids) if d]
    if not ids:
        return {}
    rows = (
        db.query(KBDocument.document_id, KBDocument.title, KBDocument.filename)
        .filter(KBDocument.kb_id == kb_id, KBDocument.document_id.in_(ids))
        .all()
    )
    return {row.document_id: (row.title or row.filename or row.document_id) for row in rows}
