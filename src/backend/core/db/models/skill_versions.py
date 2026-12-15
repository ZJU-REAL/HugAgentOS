"""SQLAlchemy ORM models — skill version history.

Every change to an ``admin_skills`` row's SKILL.md or files leaves one row here, so a
skill can be inspected and rolled back version by version. Rows are written by
``core.capabilities.skills.versions`` (explicitly, or from its flush listener for writers
that do not call it).
"""
from sqlalchemy import Column, Index, Integer, String, Text, UniqueConstraint, event
from sqlalchemy.orm import Session

from core.db.engine import Base
from core.db.models.column_types import JSONType
from core.db.utc_datetime import UTCDateTime
from core.infra.time import utc_now


class AdminSkillVersion(Base):
    """One immutable snapshot of a skill: SKILL.md plus its extra files."""

    __tablename__ = "admin_skill_versions"

    id = Column(String(64), primary_key=True)
    skill_id = Column(String(100), nullable=False)
    # Per-skill order of creation; version strings are labels and need not sort.
    seq = Column(Integer, nullable=False)
    version = Column(String(50), nullable=False)
    skill_content = Column(Text, nullable=False)
    # Extra files are often large (base64 binaries). A version whose files did not change
    # stores NULL here and names the version that holds them in ``files_version``.
    extra_files = Column(JSONType, nullable=True)
    files_version = Column(String(50), nullable=True)
    files_hash = Column(String(64), nullable=False)
    content_hash = Column(String(64), nullable=False)
    # manual / correction / evolution / distillation / import / rollback
    source = Column(String(20), nullable=False, default="manual")
    source_ref = Column(String(128), nullable=True)
    parent_version = Column(String(50), nullable=True)
    created_by = Column(String(64), nullable=True)
    created_at = Column(UTCDateTime(timezone=True), nullable=False, default=utc_now)

    __table_args__ = (
        UniqueConstraint("skill_id", "version", name="uq_admin_skill_versions_version"),
        UniqueConstraint("skill_id", "seq", name="uq_admin_skill_versions_seq"),
        Index("idx_admin_skill_versions_skill_created", "skill_id", "created_at"),
    )


@event.listens_for(Session, "before_flush")
def _snapshot_skill_changes(session, flush_context, instances) -> None:
    """Record a version for every ``AdminSkill`` whose SKILL.md or files change.

    Registered with the model so no writer can skip it; the work lives in
    ``core.capabilities.skills.versions`` and runs only when a skill is in the flush.
    """
    from core.db.models.admin import AdminSkill

    if not any(
        isinstance(obj, AdminSkill)
        for pending in (session.new, session.dirty, session.deleted)
        for obj in pending
    ):
        return
    from core.capabilities.skills.versions import snapshot_pending_changes

    snapshot_pending_changes(session)
