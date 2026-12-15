"""Give every existing skill its first ``admin_skill_versions`` row.

Runs from the Alembic migrations (EE and CE chains) and from SQLite startup, which never
runs Alembic. Idempotent: a skill that already has history is left alone. Only
SQLAlchemy Core is used so the migration does not depend on the current ORM models (and
so the ORM flush listener does not fire).
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone

import sqlalchemy as sa

from core.db.models.column_types import JSONType
from core.db.utc_datetime import UTCDateTime

metadata = sa.MetaData()
skills_table = sa.table(
    "admin_skills",
    sa.column("skill_id", sa.String),
    sa.column("version", sa.String),
    sa.column("skill_content", sa.Text),
    sa.column("extra_files", JSONType),
    sa.column("created_by", sa.String),
)
versions_table = sa.table(
    "admin_skill_versions",
    sa.column("id", sa.String),
    sa.column("skill_id", sa.String),
    sa.column("seq", sa.Integer),
    sa.column("version", sa.String),
    sa.column("skill_content", sa.Text),
    sa.column("extra_files", JSONType),
    sa.column("files_version", sa.String),
    sa.column("files_hash", sa.String),
    sa.column("content_hash", sa.String),
    sa.column("source", sa.String),
    sa.column("source_ref", sa.String),
    sa.column("parent_version", sa.String),
    sa.column("created_by", sa.String),
    sa.column("created_at", UTCDateTime()),
)


def _hash_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _hash_files(files) -> str:
    raw = json.dumps(files or {}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def seed_initial_skill_versions(conn: sa.engine.Connection) -> int:
    """Snapshot each skill without history as version 1 (source ``import``/``initial``)."""
    inspector = sa.inspect(conn)
    if not (inspector.has_table("admin_skills") and inspector.has_table("admin_skill_versions")):
        return 0
    known = sa.select(versions_table.c.skill_id).where(
        versions_table.c.skill_id == skills_table.c.skill_id
    )
    pending = [
        row[0]
        for row in conn.execute(
            sa.select(skills_table.c.skill_id).where(~sa.exists(known))
        )
    ]
    now = datetime.now(timezone.utc)
    # One skill at a time: extra_files can be tens of megabytes per skill.
    for skill_id in pending:
        row = conn.execute(
            sa.select(
                skills_table.c.version,
                skills_table.c.skill_content,
                skills_table.c.extra_files,
                skills_table.c.created_by,
            ).where(skills_table.c.skill_id == skill_id)
        ).first()
        if row is None:
            continue
        files = dict(row.extra_files or {})
        conn.execute(
            versions_table.insert().values(
                id=uuid.uuid4().hex,
                skill_id=skill_id,
                seq=1,
                version=(row.version or "1.0.0")[:50],
                skill_content=row.skill_content or "",
                extra_files=files,
                files_version=None,
                files_hash=_hash_files(files),
                content_hash=_hash_text(row.skill_content or ""),
                source="import",
                source_ref="initial",
                parent_version=None,
                created_by=row.created_by,
                created_at=now,
            )
        )
    return len(pending)


def ensure_schema(conn: sa.engine.Connection) -> None:
    """Apply :func:`upgrade_schema` outside Alembic (SQLite startup, any edition).

    CE's metadata reconciliation already adds these; an EE database on SQLite (test
    harnesses) only gets ``create_all``, which adds tables but never columns.
    """
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    upgrade_schema(Operations(MigrationContext.configure(conn)))


def upgrade_schema(op) -> None:
    """DDL shared by the EE and CE migrations: version table, skill and run columns."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("admin_skill_versions"):
        op.create_table(
            "admin_skill_versions",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("skill_id", sa.String(100), nullable=False),
            sa.Column("seq", sa.Integer(), nullable=False),
            sa.Column("version", sa.String(50), nullable=False),
            sa.Column("skill_content", sa.Text(), nullable=False),
            sa.Column("extra_files", JSONType, nullable=True),
            sa.Column("files_version", sa.String(50), nullable=True),
            sa.Column("files_hash", sa.String(64), nullable=False),
            sa.Column("content_hash", sa.String(64), nullable=False),
            sa.Column("source", sa.String(20), nullable=False),
            sa.Column("source_ref", sa.String(128), nullable=True),
            sa.Column("parent_version", sa.String(50), nullable=True),
            sa.Column("created_by", sa.String(64), nullable=True),
            sa.Column("created_at", UTCDateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("skill_id", "version", name="uq_admin_skill_versions_version"),
            sa.UniqueConstraint("skill_id", "seq", name="uq_admin_skill_versions_seq"),
        )
        op.create_index(
            "idx_admin_skill_versions_skill_created",
            "admin_skill_versions",
            ["skill_id", "created_at"],
        )
    skill_columns = {c["name"] for c in inspector.get_columns("admin_skills")}
    for column in (
        sa.Column("module_name", sa.String(100), nullable=True),
        sa.Column("scene_name", sa.String(100), nullable=True),
        sa.Column("owner_department", sa.String(100), nullable=True),
        sa.Column("case_reference_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("case_reference_limit", sa.Integer(), nullable=False, server_default="2"),
    ):
        if column.name not in skill_columns:
            op.add_column("admin_skills", column)
    run_columns = {c["name"] for c in inspector.get_columns("chat_runs")}
    if "prompt_versions" not in run_columns:
        op.add_column("chat_runs", sa.Column("prompt_versions", JSONType, nullable=True))


def downgrade_schema(op) -> None:
    op.drop_column("chat_runs", "prompt_versions")
    with op.batch_alter_table("admin_skills") as batch:
        for name in (
            "case_reference_limit",
            "case_reference_enabled",
            "owner_department",
            "scene_name",
            "module_name",
        ):
            batch.drop_column(name)
    op.drop_index("idx_admin_skill_versions_skill_created", table_name="admin_skill_versions")
    op.drop_table("admin_skill_versions")
