"""Data access layer — knowledge base repositories.

Split out of the former monolithic ``core/db/repository.py``. The package
``__init__`` re-exports every repository class, so ``from core.db.repository
import XxxRepository`` keeps working unchanged.
"""
from core.infra.time import utc_now

from datetime import datetime
from typing import Any, Dict, List, Optional

import sqlalchemy as sa
from features.knowledge.models import KBChunk, KBDocument, KBSpace
from features.knowledge.document_status import classify_document_status, empty_document_status_counts
from sqlalchemy import desc, func, or_
from sqlalchemy.orm import Session
from core.db.paging import apply_page


class KBRepository:
    """Repository for knowledge base operations."""

    def __init__(self, db: Session):
        self.db = db

    def get_space(self, kb_id: str) -> Optional[KBSpace]:
        """Get KB space by ID."""
        return (
            self.db.query(KBSpace)
            .filter(KBSpace.kb_id == kb_id, KBSpace.deleted_at.is_(None))
            .first()
        )

    def list_spaces(self, user_id: str) -> List[KBSpace]:
        """List all KB spaces for a user."""
        return (
            self.db.query(KBSpace)
            .filter(KBSpace.user_id == user_id, KBSpace.deleted_at.is_(None))
            .all()
        )

    def list_public_spaces(self) -> List[KBSpace]:
        """List all public KB spaces (visibility == 'public'), regardless of owner.

        Public spaces are admin-managed shared knowledge bases that every user can
        see in the catalog and retrieve from. Ordered by creation time (oldest first).
        """
        return (
            self.db.query(KBSpace)
            .filter(KBSpace.visibility == "public", KBSpace.deleted_at.is_(None))
            .order_by(KBSpace.created_at)
            .all()
        )

    def get_public_space(self, kb_id: str) -> Optional[KBSpace]:
        """Get a public KB space by ID (visibility == 'public', not deleted)."""
        return (
            self.db.query(KBSpace)
            .filter(
                KBSpace.kb_id == kb_id, KBSpace.visibility == "public", KBSpace.deleted_at.is_(None)
            )
            .first()
        )

    def list_shared_spaces(self) -> List[KBSpace]:
        """List admin-managed shared KB spaces (visibility public or scoped).

        The admin console needs to manage both "public to everyone" and "designated-visibility" shared bases, so scoped is included.
        """
        return (
            self.db.query(KBSpace)
            .filter(KBSpace.visibility.in_(("public", "scoped")), KBSpace.deleted_at.is_(None))
            .order_by(KBSpace.created_at)
            .all()
        )

    def get_shared_space(self, kb_id: str) -> Optional[KBSpace]:
        """Get a shared KB space (visibility public or scoped, not deleted)."""
        return (
            self.db.query(KBSpace)
            .filter(
                KBSpace.kb_id == kb_id,
                KBSpace.visibility.in_(("public", "scoped")),
                KBSpace.deleted_at.is_(None),
            )
            .first()
        )

    def create_space(self, space_data: Dict[str, Any]) -> KBSpace:
        """Create a new KB space."""
        space = KBSpace(**space_data)
        self.db.add(space)
        self.db.commit()
        self.db.refresh(space)
        return space

    def update_space(self, kb_id: str, update_data: Dict[str, Any]) -> Optional[KBSpace]:
        """Update a KB space."""
        space = self.get_space(kb_id)
        if not space:
            return None

        for key, value in update_data.items():
            setattr(space, key, value)

        space.updated_at = utc_now()
        self.db.commit()
        self.db.refresh(space)
        return space

    def get_document(self, document_id: str) -> Optional[KBDocument]:
        """Get KB document by ID."""
        return (
            self.db.query(KBDocument)
            .filter(KBDocument.document_id == document_id, KBDocument.deleted_at.is_(None))
            .first()
        )

    def list_documents(
        self,
        kb_id: str,
        page: int = 1,
        page_size: int = 20,
        keyword: Optional[str] = None,
        statuses: Optional[List[str]] = None,
        exclude_statuses: Optional[List[str]] = None,
    ) -> tuple[List[KBDocument], int]:
        """List documents in a KB space, optionally filtered by title/filename keyword and indexing status."""
        query = self.db.query(KBDocument).filter(
            KBDocument.kb_id == kb_id, KBDocument.deleted_at.is_(None)
        )
        if statuses:
            query = query.filter(KBDocument.indexing_status.in_(statuses))
        if exclude_statuses:
            query = query.filter(KBDocument.indexing_status.notin_(exclude_statuses))
        if keyword and keyword.strip():
            like = f"%{keyword.strip()}%"
            query = query.filter(
                sa.or_(KBDocument.title.ilike(like), KBDocument.filename.ilike(like))
            )

        total = query.count()
        documents = (
            apply_page(query.order_by(desc(KBDocument.uploaded_at)), page=page, page_size=page_size).all()
        )

        return documents, total

    def document_char_counts(self, document_ids: List[str]) -> dict[str, int]:
        """Characters of parsed text per document: the end offset of its last chunk.

        Documents with no chunks yet (still indexing, or failed before chunking) are absent.
        """
        if not document_ids:
            return {}
        rows = (
            self.db.query(KBChunk.document_id, func.max(KBChunk.char_end))
            .filter(KBChunk.document_id.in_(document_ids))
            .group_by(KBChunk.document_id)
            .all()
        )
        return {document_id: int(end) for document_id, end in rows if end}

    def count_document_statuses(self, kb_id: str, keyword: Optional[str] = None) -> dict[str, int]:
        """Count indexing states across the full KB, independent of pagination."""
        query = self.db.query(
            KBDocument.indexing_status,
            func.count(KBDocument.document_id),
        ).filter(KBDocument.kb_id == kb_id, KBDocument.deleted_at.is_(None))
        if keyword and keyword.strip():
            like = f"%{keyword.strip()}%"
            query = query.filter(
                sa.or_(KBDocument.title.ilike(like), KBDocument.filename.ilike(like))
            )

        counts = empty_document_status_counts()
        for status, count in query.group_by(KBDocument.indexing_status).all():
            counts[classify_document_status(status)] += int(count or 0)
        return counts

    def create_document(self, document_data: Dict[str, Any]) -> KBDocument:
        """Create a new KB document."""
        document = KBDocument(**document_data)
        self.db.add(document)
        self.db.commit()
        self.db.refresh(document)
        return document


#: folder_id sentinel for list_by_user_with_chat: root directory only (user_folder_id IS NULL).
