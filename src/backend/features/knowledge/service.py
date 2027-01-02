"""Knowledge base business logic."""
from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, List, Optional

from core.foundation.db.models import UserShadow
from core.foundation.db.repository import ArtifactRepository, AuditLogRepository
from core.foundation.infra.exceptions import BadRequestError
from core.foundation.infra.time import utc_now
from core.workspace.files.edition import can_access_artifact
from features.knowledge import index_queue
from features.knowledge.cleanup import delete_document_files
from features.knowledge.constants import SYSTEM_KB_OWNER_ID
from features.knowledge.kb_assets import drop_document_assets
from features.knowledge.models import KBChunk, KBDocument, KBSpace
from features.knowledge.repository import KBRepository
from features.knowledge.wiki.config import index_modes_of
from sqlalchemy import case, func
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)
SYSTEM_KB_OWNER_NAME = "系统公共知识库"

def _extra_dict(obj: Any) -> Dict[str, Any]:
    extra = getattr(obj, "extra_data", None)
    return extra if isinstance(extra, dict) else {}

def _doc_summary(document: KBDocument) -> Dict[str, Any]:
    return {
        "document_id": document.document_id,
        "kb_id": document.kb_id,
        "title": document.title,
        "filename": document.filename,
        "size_bytes": document.size_bytes,
        "uploaded_at": document.uploaded_at.isoformat() if document.uploaded_at else "",
    }

class KBService:
    def __init__(self, db: Session):
        self.db = db
        self.repo = KBRepository(db)
        self.audit_repo = AuditLogRepository(db)

    def _audit(
        self,
        user_id: str,
        action: str,
        resource_type: str,
        resource_id: str,
        status: str = "success",
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        entry: Dict[str, Any] = {
            "user_id": user_id,
            "action": action,
            "resource_type": resource_type,
            "resource_id": resource_id,
            "status": status,
        }
        if details is not None:
            entry["details"] = details
        self.audit_repo.create(entry)

    def _has_kb_level(self, space: Any, user_id: str, required: str) -> bool:
        if not space:
            return False
        from features.knowledge.edition import has_kb_permission, resolve_local_kb_level
        return has_kb_permission(resolve_local_kb_level(self.db, user_id, space.kb_id), required)

    def ensure_system_owner(self) -> str:
        """Ensure the synthetic system owner row exists; return its user_id."""
        if self.db.query(UserShadow).filter(UserShadow.user_id == SYSTEM_KB_OWNER_ID).first():
            return SYSTEM_KB_OWNER_ID
        self.db.add(UserShadow(
            user_id=SYSTEM_KB_OWNER_ID,
            username=SYSTEM_KB_OWNER_NAME,
            extra_data={"system_account": True, "purpose": "public_kb_owner"},
        ))
        self.db.commit()
        return SYSTEM_KB_OWNER_ID

    def _is_system_managed_space(self, space: Any) -> bool:
        return bool(_extra_dict(space).get("system_managed"))

    def _require_admin_space(self, kb_id: str, user_id: str, fail_action: str):
        space = self.repo.get_space(kb_id)
        if space and self._is_system_managed_space(space):
            self._audit(user_id, fail_action, "kb_space", kb_id, "failure", {"reason": "system_managed"})
            return None
        if not self._has_kb_level(space, user_id, "admin"):
            self._audit(user_id, fail_action, "kb_space", kb_id, "failure", {"reason": "not_found_or_unauthorized"})
            return None
        return space

    def delete_space(self, kb_id: str, user_id: str) -> bool:
        """Soft-delete a KB space and purge its Milvus vectors."""
        space = self._require_admin_space(kb_id, user_id, "kb.space.delete.failed")
        if not space:
            return False
        space.deleted_at = utc_now()
        self.db.commit()
        self._audit(user_id, "kb.space.deleted", "kb_space", kb_id)
        self._purge_vectors("delete_space_vectors", kb_id)
        return True

    def delete_document(self, document_id: str, user_id: str) -> bool:
        """Delete a KB document: its row stays marked, its text, images, original file and vectors go."""
        document = self.repo.get_document(document_id)
        if not document:
            return False
        space = self.repo.get_space(document.kb_id)
        if not self._has_kb_level(space, user_id, "edit"):
            self._audit(
                user_id, "kb.document.delete.failed", "kb_document", document_id,
                "failure", {"reason": "not_found_or_unauthorized"},
            )
            return False
        # 同时删两次时只有一次算数；行锁也让正在跑的索引看到删除后停手
        gone = (
            self.db.query(KBDocument)
            .filter(KBDocument.document_id == document_id, KBDocument.deleted_at.is_(None))
            .update({"deleted_at": utc_now()}, synchronize_session=False)
        )
        if not gone:
            self.db.rollback()
            return False
        self.db.query(KBChunk).filter(KBChunk.document_id == document_id).delete(synchronize_session=False)
        asset_keys = drop_document_assets(self.db, document_id)
        self._count_document(space, -1, -(document.size_bytes or 0))
        self.db.commit()
        self._audit(
            user_id, "kb.document.deleted", "kb_document", document_id,
            details={"kb_id": document.kb_id, "filename": document.filename},
        )
        self._enqueue_wiki_retract(space, document_id)
        self._purge_vectors("delete_document_vectors", document_id, document.kb_id)
        delete_document_files(self.db, document, asset_keys)
        return True

    @staticmethod
    def _purge_vectors(deleter: str, *args: str) -> None:
        try:
            from features.knowledge import vector_indexing
            getattr(vector_indexing, deleter)(*args)
        except Exception as exc:
            logger.warning("Milvus cleanup failed (%s%s): %s", deleter, args, exc)

    def _enqueue_wiki_retract(self, space: Any, document_id: str) -> None:
        try:
            from features.knowledge.wiki.config import wiki_enabled
            from features.knowledge.wiki.jobs import enqueue_retract
            if space is None or not wiki_enabled(space):
                return
            enqueue_retract(self.db, space.kb_id, [document_id])
        except Exception as exc:  # noqa: BLE001
            logger.warning("文档 %s 的 Wiki 血缘摘除入队失败: %s", document_id, exc)

    def create_space(
        self,
        user_id: str,
        name: str,
        description: Optional[str] = None,
        chunk_method: str = "semantic",
        metadata: Optional[Dict[str, Any]] = None,
        visibility: str = "private",
        initial_grants: Optional[list[tuple[str, str]]] = None,
        granted_by: Optional[str] = None,
    ) -> Dict[str, Any]:
        space = self.repo.create_space({
            "kb_id": f"kb_{uuid.uuid4().hex[:16]}",
            "user_id": user_id,
            "name": name,
            "description": description,
            "visibility": visibility,
            "chunk_method": chunk_method,
            "extra_data": metadata or {},
        })
        grants = [
            (str(kind).strip(), str(principal_id).strip())
            for kind, principal_id in (initial_grants or [])
            if str(kind).strip() and str(principal_id).strip()
        ]
        if grants:
            from features.knowledge.edition import grant_initial_access
            grant_initial_access(self.db, space.kb_id, grants, granted_by=granted_by or user_id)
        self._audit(user_id, "kb.space.created", "kb_space", space.kb_id)
        return {
            "kb_id": space.kb_id,
            "name": space.name,
            "description": space.description,
            "document_count": space.document_count,
            "created_at": space.created_at.isoformat(),
        }

    def update_space(
        self,
        kb_id: str,
        user_id: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
        index_modes: Optional[List[str]] = None,
        wiki_config: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        space = self._require_admin_space(kb_id, user_id, "kb.space.update.failed")
        if not space:
            return None
        update_data: Dict[str, Any] = {}
        if name is not None:
            update_data["name"] = name
        if description is not None:
            update_data["description"] = description
        if index_modes is not None or wiki_config is not None:
            from features.knowledge.wiki.config import normalize_index_modes
            metadata = dict(space.extra_data or {})
            if index_modes is not None:
                metadata["index_modes"] = normalize_index_modes(index_modes)
            if wiki_config is not None:
                merged = dict(metadata.get("wiki_config") or {})
                merged.update({k: v for k, v in wiki_config.items() if v is not None})
                metadata["wiki_config"] = merged
            update_data["extra_data"] = metadata
        updated = self.repo.update_space(kb_id, update_data)
        if not updated:
            return None
        self._audit(user_id, "kb.space.updated", "kb_space", kb_id)
        return {
            "kb_id": updated.kb_id,
            "name": updated.name,
            "description": updated.description,
            "document_count": updated.document_count,
            "created_at": updated.created_at.isoformat() if updated.created_at else "",
            "updated_at": updated.updated_at.isoformat() if updated.updated_at else "",
        }

    def _count_document(self, space: Any, documents: int, size_bytes: int) -> None:
        """Move the space's counters in SQL, so concurrent uploads and deletions all count."""
        def moved(column, by: int):
            total = func.coalesce(column, 0) + by
            return case((total > 0, total), else_=0)
        self.db.query(KBSpace).filter(KBSpace.kb_id == space.kb_id).update(
            {
                KBSpace.document_count: moved(KBSpace.document_count, documents),
                KBSpace.total_size_bytes: moved(KBSpace.total_size_bytes, size_bytes),
            },
            synchronize_session=False,
        )

    def _record_new_document(self, space: Any, doc_data: Dict[str, Any], indexing: Dict[str, Any]) -> KBDocument:
        """Create the document already queued with its parameters, and count it, in one transaction."""
        document = KBDocument(**doc_data)
        self.db.add(document)
        index_queue.enqueue(self.db, document, **indexing, commit=False)
        self._count_document(space, 1, document.size_bytes)
        self.db.commit()
        self.db.refresh(document)
        return document

    def upload_document(
        self,
        kb_id: str,
        user_id: str,
        title: str,
        filename: str,
        size_bytes: int,
        mime_type: str,
        storage_key: str,
        checksum: Optional[str] = None,
        chunk_method: Optional[str] = None,
        indexing_config: Optional[Dict[str, Any]] = None,
        index_modes: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        space = self.repo.get_space(kb_id)
        if space and self._is_system_managed_space(space):
            raise PermissionError("System managed KB space does not allow manual uploads")
        if not self._has_kb_level(space, user_id, "edit"):
            raise PermissionError("Access denied to this KB space")
        document = self._record_new_document(space, {
            "document_id": f"doc_{uuid.uuid4().hex[:16]}",
            "kb_id": kb_id,
            "title": title,
            "filename": filename,
            "size_bytes": size_bytes,
            "mime_type": mime_type,
            "storage_key": storage_key,
            "checksum": checksum,
        }, {
            "user_id": user_id,
            "chunk_method": chunk_method or space.chunk_method or "semantic",
            "indexing_config": indexing_config or _extra_dict(space).get("indexing_config"),
            "index_modes": index_modes,
        })
        self._audit(
            user_id, "kb.document.uploaded", "kb_document", document.document_id,
            details={"kb_id": kb_id, "filename": filename},
        )
        return _doc_summary(document)

    def add_artifact_to_space(self, artifact_id: str, user_id: str, kb_id: str) -> Dict[str, Any]:
        """Create a KB document from an existing user artifact."""
        artifact = ArtifactRepository(self.db).get_by_id(artifact_id)
        if not artifact or not can_access_artifact(self.db, user_id, artifact):
            raise ValueError("资源不存在或无权限")
        space = self.repo.get_space(kb_id)
        if not space:
            raise ValueError("知识库不存在")
        if space.user_id != user_id:
            raise PermissionError("只能加入到你自己的私有知识库")
        if self._is_system_managed_space(space):
            raise PermissionError("系统托管知识库不支持手动加入文件")
        chunk_method = space.chunk_method or "semantic"
        indexing_config = _extra_dict(space).get("indexing_config")
        size_bytes = artifact.size_bytes or 0
        if size_bytes <= 0:
            raise BadRequestError(message="文件是空的，没有可以加入知识库的内容", data={"artifact_id": artifact_id})
        # 锁住库再查重：连点两次、或两个页面同时加，只能加进去一份
        self.db.query(KBSpace.kb_id).filter(KBSpace.kb_id == kb_id).with_for_update().one()
        existing = (
            self.db.query(KBDocument)
            .filter(
                KBDocument.kb_id == kb_id,
                KBDocument.deleted_at.is_(None),
                KBDocument.extra_data["source_artifact_id"].as_string() == artifact_id,
            )
            .first()
        )
        if existing is not None:
            self.db.commit()
            return {**_doc_summary(existing), "already_exists": True, "chunk_method": chunk_method}
        from features.knowledge.quota import enforce_private_kb_upload
        enforce_private_kb_upload(self.db, space, size_bytes)
        document = self._record_new_document(space, {
            "document_id": f"doc_{uuid.uuid4().hex[:16]}",
            "kb_id": kb_id,
            "title": artifact.title or artifact.filename or artifact.artifact_id,
            "filename": artifact.filename or artifact.title or artifact.artifact_id,
            "size_bytes": size_bytes,
            "mime_type": artifact.mime_type or "application/octet-stream",
            "storage_key": artifact.storage_key,
            "checksum": None,
            "extra_data": {"source": "my_space_manual", "source_artifact_id": artifact_id},
        }, {
            "user_id": user_id,
            "chunk_method": chunk_method,
            "indexing_config": indexing_config,
            "index_modes": index_modes_of(space),
        })
        self._audit(
            user_id, "kb.document.added_from_my_space", "kb_document", document.document_id,
            details={"kb_id": kb_id, "artifact_id": artifact_id},
        )
        return {
            **_doc_summary(document),
            "already_exists": False,
            "chunk_method": chunk_method,
            "indexing_config": indexing_config,
        }
