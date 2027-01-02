"""Prompt version pool: one row per version, so editors only contend on the version they edit."""
from sqlalchemy import Column, ForeignKeyConstraint, Integer, String, Text

from core.foundation.db.engine import Base
from core.foundation.db.models.column_types import JSONType
from core.foundation.db.utc_datetime import UTCDateTime
from core.foundation.infra.time import utc_now


class PromptPoolVersion(Base):
    """One prompt version of one kind. ``revision`` is the optimistic-lock counter."""

    __tablename__ = "prompt_pool_versions"

    kind = Column(String(64), primary_key=True)
    version_id = Column(String(100), primary_key=True)
    name = Column(String(255), nullable=False, default="")
    description = Column(Text, nullable=False, default="")
    parts = Column(JSONType, nullable=False, default=list)
    revision = Column(Integer, nullable=False, default=1)
    #: Built-in markdown parts already offered to this version. Seeding adds only parts not
    #: listed here, so a built-in part an administrator deleted stays deleted.
    seeded_part_ids = Column(JSONType, nullable=True)
    created_at = Column(UTCDateTime(timezone=True), nullable=False, default=utc_now)
    updated_at = Column(UTCDateTime(timezone=True), nullable=False, default=utc_now)
    updated_by = Column(String(64), nullable=True)


class PromptPoolActive(Base):
    """Which version each kind runs. The key forbids deleting the version that is active."""

    __tablename__ = "prompt_pool_active"

    kind = Column(String(64), primary_key=True)
    version_id = Column(String(100), nullable=False)
    updated_at = Column(UTCDateTime(timezone=True), nullable=False, default=utc_now)
    updated_by = Column(String(64), nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["kind", "version_id"],
            ["prompt_pool_versions.kind", "prompt_pool_versions.version_id"],
            name="fk_prompt_pool_active_version",
            ondelete="RESTRICT",
        ),
    )


class PromptPoolKind(Base):
    """An administrator-created kind (tab). Built-in kinds live in code."""

    __tablename__ = "prompt_pool_kinds"

    key = Column(String(64), primary_key=True)
    label = Column(String(60), nullable=False)
    created_at = Column(UTCDateTime(timezone=True), nullable=False, default=utc_now)
    created_by = Column(String(64), nullable=True)
