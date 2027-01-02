"""Edition-neutral knowledge retrieval facade."""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List

from features.knowledge.edition import get_accessible_local_kb_ids, is_shared_visibility
from features.knowledge.edition import RETRIEVE_TOTAL_TIMEOUT_SECONDS, DatasetRetrievalTimeoutError, DatasetRetrievalUnavailableError, list_external_datasets, retrieve_dataset_content_async
from extensions.mcp_servers.retrieve_dataset_content_mcp.local_impl import (
    LocalKnowledgeBaseTimeoutError,
    _build_runtime_local_kb_section,
    retrieve_local_kb,
)

_logger = logging.getLogger(__name__)

# Document titles listed for each knowledge base.
_TITLES_PER_KB = 20


def _latest_titles(db, kb_ids: List[str]) -> Dict[str, List[str]]:
    """Titles of the latest documents of each knowledge base, newest first, in one query."""
    from sqlalchemy import func

    from features.knowledge.models import KBDocument

    rank = func.row_number().over(
        partition_by=KBDocument.kb_id, order_by=KBDocument.uploaded_at.desc()
    ).label("rank")
    ranked = (
        db.query(KBDocument.kb_id, KBDocument.title, rank)
        .filter(KBDocument.kb_id.in_(kb_ids), KBDocument.deleted_at.is_(None))
        .subquery()
    )
    titles: Dict[str, List[str]] = {}
    for kb_id, title in (
        db.query(ranked.c.kb_id, ranked.c.title)
        .filter(ranked.c.rank <= _TITLES_PER_KB)
        .order_by(ranked.c.kb_id, ranked.c.rank)
    ):
        titles.setdefault(kb_id, []).append(title)
    return titles


def _list_local_datasets(
    *, allowed_kb_ids: str | None, current_user_id: str | None
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    shared_items: List[Dict[str, Any]] = []
    private_items: List[Dict[str, Any]] = []
    try:
        from core.foundation.db.engine import SessionLocal
        from features.knowledge.models import KBSpace

        allowed = {item.strip() for item in (allowed_kb_ids or "").split(",") if item.strip()}
        user_id = (current_user_id or "").strip() or os.getenv("CURRENT_USER_ID", "").strip()
        with SessionLocal() as db:
            query = db.query(KBSpace).filter(KBSpace.deleted_at.is_(None))
            if allowed:
                query = query.filter(KBSpace.kb_id.in_(allowed))
            elif user_id:
                accessible = get_accessible_local_kb_ids(db, user_id)
                query = query.filter(KBSpace.kb_id.in_(accessible or {"__none__"}))
            spaces = query.all()
            titles = _latest_titles(db, [space.kb_id for space in spaces])
            for space in spaces:
                docs = titles.get(space.kb_id, [])
                shared = is_shared_visibility(space.visibility)
                item = {
                    "kb_id": space.kb_id,
                    "name": space.name,
                    "description": space.description or "",
                    "document_count": space.document_count or len(docs),
                    "document_titles": [title for title in docs if title],
                    "type": "public" if shared else "private",
                }
                (shared_items if shared else private_items).append(item)
    except Exception as exc:
        _logger.warning("Failed to list local knowledge bases: %s", exc)
    return shared_items, private_items


def list_all_datasets(
    *,
    allowed_dataset_ids: str | None = None,
    allowed_kb_ids: str | None = None,
    current_user_id: str | None = None,
) -> Dict[str, Any]:
    from features.knowledge.edition import is_enabled

    local_shared, private_items = _list_local_datasets(
        allowed_kb_ids=allowed_kb_ids, current_user_id=current_user_id
    )
    if is_enabled():
        public_items = list_external_datasets(
            allowed_dataset_ids=allowed_dataset_ids,
            current_user_id=current_user_id,
        )
    else:
        public_items = local_shared
    return {
        "public_datasets": public_items,
        "private_datasets": private_items,
        "total": len(public_items) + len(private_items),
    }


__all__ = [
    "DatasetRetrievalTimeoutError",
    "DatasetRetrievalUnavailableError",
    "LocalKnowledgeBaseTimeoutError",
    "RETRIEVE_TOTAL_TIMEOUT_SECONDS",
    "_build_runtime_local_kb_section",
    "list_all_datasets",
    "retrieve_dataset_content_async",
    "retrieve_local_kb",
]
