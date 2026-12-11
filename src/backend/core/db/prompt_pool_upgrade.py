"""Move the legacy single-row prompt pool (``content_blocks.prompt_versions``) into row tables.

The old pool was one JSON document rewritten in full on every save, so two administrators
saving anything at the same time overwrote each other. The new tables hold one row per
version. This module converts the old document; it runs from the Alembic migrations, from
the SQLite schema reconcile (SQLite never runs Alembic) and from snapshot import, which
still carries the legacy document shape so old snapshots keep importing.

Only SQLAlchemy Core is used here so migrations do not depend on the current ORM models.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from typing import Any, Mapping

import sqlalchemy as sa

from core.db.models.column_types import JSONType
from core.db.utc_datetime import UTCDateTime

LEGACY_BLOCK_ID = "prompt_versions"
DEFAULT_VERSION_ID = "default"

metadata = sa.MetaData()
versions_table = sa.Table(
    "prompt_pool_versions",
    metadata,
    sa.Column("kind", sa.String(64), primary_key=True),
    sa.Column("version_id", sa.String(100), primary_key=True),
    sa.Column("name", sa.String(255), nullable=False),
    sa.Column("description", sa.Text(), nullable=False),
    sa.Column("parts", JSONType, nullable=False),
    sa.Column("revision", sa.Integer(), nullable=False),
    sa.Column("seeded_part_ids", JSONType),
    sa.Column("created_at", UTCDateTime(), nullable=False),
    sa.Column("updated_at", UTCDateTime(), nullable=False),
    sa.Column("updated_by", sa.String(64)),
)
active_table = sa.Table(
    "prompt_pool_active",
    metadata,
    sa.Column("kind", sa.String(64), primary_key=True),
    sa.Column("version_id", sa.String(100), nullable=False),
    sa.Column("updated_at", UTCDateTime(), nullable=False),
    sa.Column("updated_by", sa.String(64)),
)
kinds_table = sa.Table(
    "prompt_pool_kinds",
    metadata,
    sa.Column("key", sa.String(64), primary_key=True),
    sa.Column("label", sa.String(60), nullable=False),
    sa.Column("created_at", UTCDateTime(), nullable=False),
    sa.Column("created_by", sa.String(64)),
)
blocks_table = sa.table(
    "content_blocks",
    sa.column("id", sa.String),
    sa.column("payload", sa.JSON),
    sa.column("updated_at", UTCDateTime()),
    sa.column("updated_by", sa.String),
)


def _parse_time(value: Any, fallback: datetime) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return fallback
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return fallback


def _apply_legacy_fixups(versions: list[dict[str, Any]], active: dict[str, str]) -> None:
    """One-time renames the old seed applied to the document, kept for unconverted pools."""
    v4 = next((v for v in versions if v["kind"] == "system" and v["id"] == "v4"), None)
    has_default = any(v["kind"] == "system" and v["id"] == DEFAULT_VERSION_ID for v in versions)
    if v4 is not None and not has_default:
        v4["id"] = DEFAULT_VERSION_ID
        if str(v4.get("name") or "").startswith("v4 - 标准版"):
            v4["name"] = "default - 标准系统提示词"
        if active.get("system") == "v4":
            active["system"] = DEFAULT_VERSION_ID

    if any(v["kind"] == "plan_mode" and v["id"] == DEFAULT_VERSION_ID for v in versions):
        return
    extracted: str | None = None
    for version in versions:
        if version["kind"] != "system":
            continue
        kept = []
        for part in version.get("parts") or []:
            if (part.get("part_id") or "").strip() == "system/90_plan_mode":
                if extracted is None and (part.get("content") or "").strip():
                    extracted = part["content"]
                continue
            kept.append(part)
        version["parts"] = kept
    if extracted:
        versions.append(
            {
                "id": DEFAULT_VERSION_ID,
                "kind": "plan_mode",
                "name": "default - 计划模式（从 v4 迁移）",
                "description": "由历史 v4 system/90_plan_mode 片段迁移而来的 plan_mode 默认版本",
                "parts": [
                    {
                        "part_id": "plan_mode",
                        "display_name": "plan_mode",
                        "content": extracted,
                        "sort_order": 0,
                        "is_enabled": True,
                    }
                ],
            }
        )
        active["plan_mode"] = DEFAULT_VERSION_ID


def rows_from_payload(
    payload: Mapping[str, Any] | None, *, updated_by: str | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Turn a legacy pool document into (version rows, active rows, kind rows).

    Invalid entries are dropped; a repeated (kind, id) keeps the last copy, which is the one
    every reader of the old document saw. Active entries that name a missing version are
    dropped, because the new active table may only point at an existing version.
    """
    now = datetime.now(timezone.utc)
    source = deepcopy(dict(payload or {}))
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for raw in source.get("versions") or []:
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("kind") or "").strip()
        vid = str(raw.get("id") or "").strip()
        if not kind or not vid:
            continue
        by_key[(kind, vid)] = {**raw, "kind": kind, "id": vid}
    versions = list(by_key.values())
    raw_active = source.get("active")
    active = (
        {str(k): str(v) for k, v in raw_active.items() if k and v}
        if isinstance(raw_active, dict)
        else {}
    )
    _apply_legacy_fixups(versions, active)

    version_rows: dict[tuple[str, str], dict[str, Any]] = {}
    for v in versions:
        created = _parse_time(v.get("created_at"), now)
        version_rows[(v["kind"], v["id"])] = {
            "kind": v["kind"][:64],
            "version_id": v["id"][:100],
            "name": str(v.get("name") or v["id"])[:255],
            "description": str(v.get("description") or ""),
            "parts": [p for p in (v.get("parts") or []) if isinstance(p, dict)],
            "revision": 1,
            "created_at": created,
            "updated_at": _parse_time(v.get("updated_at"), created),
            "updated_by": (str(v.get("updated_by"))[:64] if v.get("updated_by") else updated_by),
        }
    active_rows = [
        {"kind": kind, "version_id": vid, "updated_at": now, "updated_by": updated_by}
        for kind, vid in active.items()
        if (kind, vid) in version_rows
    ]
    kind_rows: dict[str, dict[str, Any]] = {}
    for item in source.get("custom_kinds") or []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        if key:
            kind_rows[key] = {
                "key": key[:64],
                "label": str(item.get("label") or key)[:60],
                "created_at": now,
                "created_by": updated_by,
            }
    return list(version_rows.values()), active_rows, list(kind_rows.values())


def payload_from_rows(conn: sa.engine.Connection) -> dict[str, Any]:
    """Rebuild the legacy document shape (used by snapshot export and the downgrade)."""
    versions = []
    for row in conn.execute(
        sa.select(versions_table).order_by(versions_table.c.kind, versions_table.c.created_at)
    ).mappings():
        versions.append(
            {
                "id": row["version_id"],
                "kind": row["kind"],
                "name": row["name"],
                "description": row["description"],
                "parts": row["parts"] or [],
                "created_at": row["created_at"].isoformat() if row["created_at"] else None,
                "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
                "updated_by": row["updated_by"],
            }
        )
    active = {
        row.kind: row.version_id
        for row in conn.execute(sa.select(active_table.c.kind, active_table.c.version_id))
    }
    custom_kinds = [
        {"key": row.key, "label": row.label}
        for row in conn.execute(
            sa.select(kinds_table.c.key, kinds_table.c.label).order_by(kinds_table.c.created_at)
        )
    ]
    return {"active": active, "versions": versions, "custom_kinds": custom_kinds}


def write_rows(
    conn: sa.engine.Connection,
    payload: Mapping[str, Any] | None,
    *,
    replace: bool,
    updated_by: str | None = None,
) -> int:
    """Write a legacy document into the row tables inside the caller's transaction.

    ``replace=True`` empties the pool first (snapshot import). Otherwise only rows that do
    not exist yet are added, so a repeated conversion never overwrites newer edits.
    Returns the number of version rows written.
    """
    versions, actives, kinds = rows_from_payload(payload, updated_by=updated_by)
    if replace:
        conn.execute(active_table.delete())
        conn.execute(versions_table.delete())
        conn.execute(kinds_table.delete())
        existing_versions: set[tuple[str, str]] = set()
        existing_active: set[str] = set()
        existing_kinds: set[str] = set()
    else:
        existing_versions = {
            (r.kind, r.version_id)
            for r in conn.execute(sa.select(versions_table.c.kind, versions_table.c.version_id))
        }
        existing_active = {r.kind for r in conn.execute(sa.select(active_table.c.kind))}
        existing_kinds = {r.key for r in conn.execute(sa.select(kinds_table.c.key))}
    new_versions = [v for v in versions if (v["kind"], v["version_id"]) not in existing_versions]
    if new_versions:
        conn.execute(versions_table.insert(), new_versions)
    new_active = [a for a in actives if a["kind"] not in existing_active]
    if new_active:
        conn.execute(active_table.insert(), new_active)
    new_kinds = [k for k in kinds if k["key"] not in existing_kinds]
    if new_kinds:
        conn.execute(kinds_table.insert(), new_kinds)
    return len(new_versions)


def create_prompt_pool_tables(conn: sa.engine.Connection) -> None:
    """Create the row tables unless a schema reconcile already did."""
    from core.db.models.prompt_pool import PromptPoolActive, PromptPoolKind, PromptPoolVersion

    for model in (PromptPoolVersion, PromptPoolActive, PromptPoolKind):
        model.__table__.create(conn, checkfirst=True)


def move_prompt_pool_to_rows(conn: sa.engine.Connection) -> int:
    """Convert and remove the legacy document, once. Idempotent; returns versions moved."""
    inspector = sa.inspect(conn)
    if not inspector.has_table("content_blocks") or not inspector.has_table("prompt_pool_versions"):
        return 0
    row = conn.execute(
        sa.select(blocks_table.c.payload).where(blocks_table.c.id == LEGACY_BLOCK_ID)
    ).first()
    if row is None:
        return 0
    payload = row.payload if isinstance(row.payload, dict) else {}
    moved = write_rows(conn, payload, replace=False, updated_by="prompt_pool_upgrade")
    conn.execute(blocks_table.delete().where(blocks_table.c.id == LEGACY_BLOCK_ID))
    return moved


def move_prompt_pool_to_document(conn: sa.engine.Connection) -> None:
    """Downgrade: write the rows back as the legacy document."""
    payload = payload_from_rows(conn)
    conn.execute(blocks_table.delete().where(blocks_table.c.id == LEGACY_BLOCK_ID))
    conn.execute(
        blocks_table.insert().values(
            id=LEGACY_BLOCK_ID,
            payload=payload,
            updated_at=datetime.now(timezone.utc),
            updated_by="prompt_pool_downgrade",
        )
    )
