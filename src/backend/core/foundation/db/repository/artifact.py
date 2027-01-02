"""Data access layer — artifact repositories."""

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from core.foundation.db.constants import DEFAULT_PAGE_SIZE
from core.foundation.db.models import Artifact, ChatSession
from core.foundation.db.paging import apply_page
from core.foundation.db.personal.file_names import personal_artifact_predicates
from core.foundation.db.repository._crud import create_record
from core.foundation.infra.time import utc_now
from sqlalchemy import desc, func, or_
from sqlalchemy.orm import Session, defer

ROOT_FOLDER_SENTINEL = "__root__"


@dataclass(frozen=True)
class ArtifactFilter:
    """Which of a user's files a list shows; None shows all."""

    mime_prefix: Optional[str] = None  # "image/", or "document" for everything else
    keyword: Optional[str] = None
    source_kind: Optional[str] = None  # user_upload / ai_generated
    personal_only: bool = True
    folder_id: Optional[str] = None  # a personal folder, or ROOT_FOLDER_SENTINEL


class ArtifactRepository:
    """Repository for artifact operations."""

    def __init__(self, db: Session):
        self.db = db

    def get_by_id(self, artifact_id: str) -> Optional[Artifact]:
        return self.db.query(Artifact).filter(Artifact.artifact_id == artifact_id, Artifact.deleted_at.is_(None)).first()

    def list_by_ids_for_user(self, artifact_ids: list[str], user_id: str) -> list[Artifact]:
        if not artifact_ids:
            return []
        return self.db.query(Artifact).filter(
            Artifact.artifact_id.in_(artifact_ids), Artifact.user_id == user_id, Artifact.deleted_at.is_(None)
        ).all()

    def soft_delete_owned(self, artifact_id: str, user_id: str) -> bool:
        artifact = self.db.query(Artifact).filter(
            Artifact.artifact_id == artifact_id, Artifact.user_id == user_id, Artifact.deleted_at.is_(None)
        ).first()
        if not artifact:
            return False
        artifact.deleted_at = utc_now()
        self.db.commit()
        return True

    def list_by_user(
        self, user_id: str, artifact_type: Optional[str] = None, page: int = 1, page_size: int = 20
    ) -> tuple[List[Artifact], int]:
        q = self.db.query(Artifact).filter(Artifact.user_id == user_id, Artifact.deleted_at.is_(None))
        if artifact_type:
            q = q.filter(Artifact.type == artifact_type)
        total = q.count()
        return q.order_by(desc(Artifact.created_at)).offset((page - 1) * page_size).limit(page_size).all(), total

    def list_by_user_with_chat(
        self, user_id: str, wanted: ArtifactFilter, *, page: int = 1, page_size: Optional[int] = DEFAULT_PAGE_SIZE,
    ) -> tuple[List[Dict[str, Any]], int]:
        q = (
            self.db.query(Artifact, ChatSession.title.label("chat_title"))
            .options(defer(Artifact.parsed_text))
            .outerjoin(ChatSession, Artifact.chat_id == ChatSession.chat_id)
            .filter(Artifact.user_id == user_id, Artifact.deleted_at.is_(None))
        )
        if wanted.personal_only:
            q = q.filter(*personal_artifact_predicates(Artifact))
            if wanted.folder_id == ROOT_FOLDER_SENTINEL:
                q = q.filter(Artifact.user_folder_id.is_(None))
            elif wanted.folder_id:
                q = q.filter(Artifact.user_folder_id == wanted.folder_id)

        if wanted.mime_prefix == "image/":
            q = q.filter(Artifact.mime_type.like("image/%"))
        elif wanted.mime_prefix == "document":
            q = q.filter(~Artifact.mime_type.like("image/%"))

        if wanted.source_kind in ("user_upload", "ai_generated"):
            dialect = self.db.bind.dialect.name if self.db.bind is not None else ""
            json_source = (
                func.jsonb_extract_path_text(Artifact.extra_data, "source")
                if dialect == "postgresql"
                else func.json_extract(Artifact.extra_data, "$.source")
            )
            q = q.filter(
                json_source == "user_upload"
                if wanted.source_kind == "user_upload"
                else or_(json_source.is_(None), json_source != "user_upload")
            )
        if wanted.keyword:
            pat = f"%{wanted.keyword}%"
            q = q.filter(or_(Artifact.filename.ilike(pat), Artifact.title.ilike(pat)))

        total = q.count()
        rows = apply_page(q.order_by(desc(Artifact.created_at)), page=page, page_size=page_size).all()
        return [{"artifact": art, "chat_title": chat_title} for art, chat_title in rows], total

    def create(self, artifact_data: Dict[str, Any]) -> Artifact:
        return create_record(self.db, Artifact, artifact_data)
