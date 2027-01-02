"""Remove what deleted knowledge leaves behind: rows in the caller's transaction, files and vectors after it."""
from __future__ import annotations

import logging
import threading
from typing import Iterable

import sqlalchemy as sa
from core.foundation.db.models import Artifact
from features.knowledge.kb_assets import delete_stored_files
from features.knowledge.models import (
    KBAsset, KBChunk, KBDocument, KBSpace, KBWikiFolder, KBWikiJob, KBWikiPage,
)
from sqlalchemy import event
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_BATCH = 500
# session.info entry: what to remove from storage and Milvus once the deletion has committed.
_PENDING = "_kb_cleanup_pending"

def _unshared_keys(db: Session, keys: Iterable[str]) -> list[str]:
    """The keys no "My Space" file (deleted ones included) and no live KB document points at."""
    wanted = [key for key in dict.fromkeys(keys) if key]
    shared: set[str] = set()
    for start in range(0, len(wanted), _BATCH):
        batch = wanted[start:start + _BATCH]
        shared.update(key for (key,) in db.query(Artifact.storage_key).filter(Artifact.storage_key.in_(batch)))
        shared.update(key for (key,) in db.query(KBDocument.storage_key).filter(
            KBDocument.storage_key.in_(batch), KBDocument.deleted_at.is_(None),
        ))
    return [key for key in wanted if key not in shared]

def delete_document_files(db: Session, document: KBDocument, asset_keys: Iterable[str]) -> None:
    """Remove a deleted document's original and images; its rows must already be committed as gone."""
    try:
        # A document added from "My Space" borrows that file; it never owns it.
        borrowed = bool((document.extra_data or {}).get("source_artifact_id"))
        original = [] if borrowed else _unshared_keys(db, [document.storage_key])
        db.commit()  # storage may be slow; do not hold the connection's transaction meanwhile
        delete_stored_files([*original, *asset_keys])
    except Exception as exc:  # noqa: BLE001 - the document is gone; a leftover file must not undo that
        logger.warning("文档 %s 的文件清理失败: %s", document.document_id, exc)

def purge_user_knowledge(db: Session, user_id: str) -> int:
    """Delete every knowledge base ``user_id`` owns, with set-based statements in the caller's transaction.

    Stored files and vectors go in the background once that transaction commits. Returns the number of
    knowledge bases. Deleting a ``UserShadow`` through the ORM already runs this.
    """
    kb_ids = [kb_id for (kb_id,) in db.query(KBSpace.kb_id).filter(KBSpace.user_id == user_id)]
    if not kb_ids:
        return 0
    borrowed = KBDocument.extra_data["source_artifact_id"].as_string()
    originals = [key for (key,) in db.query(KBDocument.storage_key).filter(
        KBDocument.kb_id.in_(kb_ids), borrowed.is_(None))]
    images = [key for (key,) in db.query(KBAsset.storage_key).filter(KBAsset.kb_id.in_(kb_ids))]
    # Children first; not left to ON DELETE CASCADE, which SQLite does not enforce by default.
    for model in (KBChunk, KBAsset, KBWikiPage, KBWikiFolder, KBWikiJob, KBDocument, KBSpace):
        db.execute(sa.delete(model).where(model.kb_id.in_(kb_ids)), execution_options={"synchronize_session": False})
    db.info.setdefault(_PENDING, []).append((kb_ids, [*_unshared_keys(db, originals), *images]))
    return len(kb_ids)

@event.listens_for(Session, "after_commit")
def _clean_after_commit(session: Session) -> None:
    if _PENDING not in session.info or session.in_nested_transaction():
        return
    pending = session.info.pop(_PENDING)
    threading.Thread(target=_clean_external, args=(pending,), name="kb-user-cleanup", daemon=True).start()

@event.listens_for(Session, "after_transaction_end")
def _drop_rolled_back(session: Session, transaction) -> None:
    if transaction.parent is None:
        session.info.pop(_PENDING, None)

def _clean_external(pending: list[tuple[list[str], list[str]]]) -> None:
    from features.knowledge.vector_indexing import delete_space_vectors
    for kb_ids, stored_keys in pending:
        delete_stored_files(stored_keys)
        for kb_id in kb_ids:
            try:
                delete_space_vectors(kb_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("知识库 %s 的向量清理失败: %s", kb_id, exc)
