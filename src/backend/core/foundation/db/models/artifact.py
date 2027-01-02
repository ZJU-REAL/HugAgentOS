"""SQLAlchemy ORM models — artifacts / content blocks."""
from core.foundation.db.utc_datetime import UTCDateTime
from core.foundation.infra.time import utc_now


from core.foundation.db.engine import Base
from core.foundation.db.edition import ArtifactEditionFields, artifact_edition_table_args
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    String,
    Text,
)
from sqlalchemy.orm import deferred, relationship
from core.foundation.db.models.column_types import JSONType


class Artifact(ArtifactEditionFields, Base):
    """Artifact table - AI-generated files (reports, charts, etc.)."""

    __tablename__ = "artifacts"

    artifact_id = Column(String(64), primary_key=True)
    chat_id = Column(String(64), ForeignKey("chat_sessions.chat_id", ondelete="SET NULL"))
    user_id = Column(
        String(64), ForeignKey("users_shadow.user_id", ondelete="CASCADE"), nullable=False
    )
    user_folder_id = Column(
        String(64),
        ForeignKey("user_folders.folder_id", ondelete="SET NULL"),
        nullable=True,
    )
    type = Column(String(50), nullable=False)
    title = Column(String(500), nullable=False)
    filename = Column(String(500), nullable=False)
    size_bytes = Column(BigInteger, nullable=False)
    mime_type = Column(String(100), nullable=False)
    storage_key = Column(Text, nullable=False)
    storage_url = Column(Text)
    extra_data = Column("metadata", JSONType, default={})
    # Lazy caches for cross-turn file reading (populated by core/workspace/files/artifacts/reader.py)
    # Can be megabytes, and almost every reader wants only the row's facts: select the column, or
    # ``undefer`` it, to get the text with the row.
    parsed_text = deferred(Column(Text, nullable=True))
    summary = Column(Text, nullable=True)
    parsed_at = Column(UTCDateTime(timezone=True), nullable=True)
    parse_error = Column(Text, nullable=True)
    created_at = Column(UTCDateTime(timezone=True), default=utc_now)
    updated_at = Column(UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now)
    deleted_at = Column(UTCDateTime(timezone=True))

    user = relationship("UserShadow", back_populates="artifacts")
    session = relationship("ChatSession", back_populates="artifacts")

    __table_args__ = (
        *artifact_edition_table_args(),
        CheckConstraint("size_bytes >= 0", name="artifacts_size_check"),
        CheckConstraint(
            "type IN ('report', 'chart', 'document', 'code', 'other')", name="artifacts_type_check"
        ),
        Index("idx_artifacts_chat_id", "chat_id"),
        Index("idx_artifacts_type", "type"),
        Index("idx_artifacts_created_at", "created_at"),
        Index("idx_artifacts_user_created", "user_id", "created_at"),
        Index(
            "idx_artifacts_deleted", "deleted_at", postgresql_where=Column("deleted_at").isnot(None)
        ),
        Index("idx_artifacts_user_folder", "user_id", "user_folder_id", "created_at"),
        Index("idx_artifacts_user_folder_id", "user_folder_id"),
    )


class ContentBlock(Base):
    """Content blocks for editable frontend sections (feature updates / capability center)."""

    __tablename__ = "content_blocks"

    # Capability snapshots and receipts use a namespace plus a full SHA-256 digest.
    id = Column(String(128), primary_key=True)
    payload = Column(JSONType, nullable=False, default=[])
    updated_at = Column(UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now)
    updated_by = Column(String(64), nullable=True)

    # Prefix searches; see core.foundation.db.upgrades.polling_indexes.
    __table_args__ = (
        Index(
            "ix_content_blocks_id_prefix", "id", postgresql_ops={"id": "varchar_pattern_ops"}
        ).ddl_if(dialect="postgresql"),
    )
