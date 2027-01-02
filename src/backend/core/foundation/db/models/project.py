"""SQLAlchemy ORM models — Projects."""
from core.foundation.db.utc_datetime import UTCDateTime
from core.foundation.infra.time import utc_now


from core.foundation.db.engine import Base
from core.foundation.db.edition import ProjectEditionFields, project_edition_table_args
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    String,
    Text,
    text,
)
from core.foundation.db.models.column_types import JSONType

_PERSONAL_LIVE = "kind = 'personal' AND deleted_at IS NULL"
_LINKED_LIVE = "linked_folder_id IS NOT NULL AND deleted_at IS NULL"


class Project(ProjectEditionFields, Base):
    """Project workspace; edition extensions add optional organization scope."""

    __tablename__ = "projects"

    project_id = Column(String(64), primary_key=True)
    name = Column(String(120), nullable=False)
    description = Column(Text)
    kind = Column(String(16), nullable=False)
    owner_user_id = Column(
        String(64), ForeignKey("users_shadow.user_id", ondelete="CASCADE"), nullable=False
    )
    linked_folder_id = Column(
        String(64), ForeignKey("user_folders.folder_id", ondelete="SET NULL"), nullable=True
    )
    instructions = Column(Text)
    icon_color = Column(String(20))
    pinned = Column(Boolean, nullable=False, default=False)
    extra_data = Column("metadata", JSONType, default={})
    created_at = Column(UTCDateTime(timezone=True), default=utc_now)
    updated_at = Column(UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now)
    last_activity_at = Column(UTCDateTime(timezone=True), default=utc_now)
    deleted_at = Column(UTCDateTime(timezone=True))

    __table_args__ = (
        *project_edition_table_args(),
        CheckConstraint(
            "length(name) >= 1 AND length(name) <= 120", name="ck_projects_name_length"
        ),
        Index(
            "ux_projects_personal_name", "owner_user_id", "name", unique=True,
            postgresql_where=text(_PERSONAL_LIVE), sqlite_where=text(_PERSONAL_LIVE),
        ),
        # A folder of My Space belongs to at most one project.
        Index(
            "uq_projects_linked_user_folder_active", "linked_folder_id", unique=True,
            postgresql_where=text(_LINKED_LIVE), sqlite_where=text(_LINKED_LIVE),
        ),
        Index("idx_projects_owner", "owner_user_id"),
        Index("idx_projects_last_activity", "last_activity_at"),
        Index("idx_projects_linked_user_folder", "linked_folder_id"),
    )


class ProjectFavorite(Base):
    """Per-user independent star (does not affect others' view of the project)."""

    __tablename__ = "project_favorites"

    project_id = Column(
        String(64), ForeignKey("projects.project_id", ondelete="CASCADE"), primary_key=True
    )
    user_id = Column(
        String(64), ForeignKey("users_shadow.user_id", ondelete="CASCADE"), primary_key=True
    )
    created_at = Column(UTCDateTime(timezone=True), default=utc_now)

    __table_args__ = (Index("idx_project_favorites_user", "user_id"),)
