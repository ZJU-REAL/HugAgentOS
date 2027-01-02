"""Revision rows in ``content_blocks``: one opaque token per configuration domain.

A writer bumps the token inside the transaction that changes the configuration;
readers in any worker compare it against the token their cache was built at.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from core.foundation.db.utc_datetime import UTCDateTime
from sqlalchemy.dialects import postgresql, sqlite

# Not the ORM class: the models register the watches that write these rows.
_BLOCKS = sa.table(
    "content_blocks",
    sa.column("id", sa.String),
    sa.column("payload", sa.JSON().with_variant(postgresql.JSONB(), "postgresql")),
    sa.column("updated_at", UTCDateTime()),
    sa.column("updated_by", sa.String),
)
_UPSERTS = {"postgresql": postgresql.insert, "sqlite": sqlite.insert}


def read_revision(db, key: str) -> str:
    """Current token ("" before the first bump). ``db`` is a Session or Connection."""
    payload = db.execute(
        sa.select(_BLOCKS.c.payload).where(_BLOCKS.c.id == key)
    ).scalar_one_or_none()
    return str((payload or {}).get("revision", ""))


def bump_revision(db, key: str, updated_by: str) -> None:
    """Upsert a fresh token in the caller's transaction (Session or Connection)."""
    dialect = db.get_bind().dialect.name if hasattr(db, "get_bind") else db.dialect.name
    if dialect not in _UPSERTS:
        raise RuntimeError(f"Unsupported configuration database: {dialect}")
    values = {
        "payload": {"revision": uuid.uuid4().hex},
        "updated_at": datetime.now(timezone.utc),
        "updated_by": updated_by,
    }
    statement = _UPSERTS[dialect](_BLOCKS).values(id=key, **values)
    db.execute(statement.on_conflict_do_update(index_elements=["id"], set_=values))
