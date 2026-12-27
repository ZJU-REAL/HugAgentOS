"""Schema and data changes of the evolution fixes, shared by the EE and CE migrations
(``evofix01`` / ``ce_evofix01``).

* Releases record when their current step began and when they first reached anyone.
* One asset has at most one release in flight, enforced by the database.
* Episodes rebuilt from history for users who never agreed to take part become private, and the
  minable rest gets an index.

Safe to run again: every step looks at what is there.
"""

from __future__ import annotations

from contextlib import nullcontext

import sqlalchemy as sa
from core.db.concurrent_indexes import without_lock_timeout
from sqlalchemy.dialects import postgresql

_BATCH = 1000
_IN_FLIGHT = "stage IN ('draft', 'replay_passed', 'shadow', 'canary')"
_SHARED = "privacy_class <> 'private'"
_COLUMNS = ("stage_started_at", "exposed_at")
_INDEXES = (
    ("uq_evolution_releases_in_flight", "evolution_releases", ["target_kind", "target_asset_id"], True, _IN_FLIGHT),
    ("idx_evolution_episodes_shared", "evolution_episodes", ["created_at"], False, _SHARED),
)

_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
_USERS = sa.table("users_shadow", sa.column("user_id", sa.String), sa.column("metadata", _JSON))
_EPISODES = sa.table(
    "evolution_episodes",
    sa.column("episode_id", sa.String),
    sa.column("user_id", sa.String),
    sa.column("backfilled", sa.Boolean),
    sa.column("privacy_class", sa.String),
)


def _agreed(metadata) -> bool:
    """Whether the user's own settings let their conversations feed evolution.

    A role or team that withholds the evolution console is not looked at here: the switch is off
    for nearly everyone, and only the application can resolve those layers.
    """
    if not isinstance(metadata, dict):
        return False
    prefs = metadata.get("evolution_prefs")
    if not (isinstance(prefs, dict) and prefs.get("enabled")):
        return False
    return metadata.get("role") == "super_admin" or metadata.get("can_use_evolution") is not False


def _make_private(conn) -> None:
    e = _EPISODES.c
    exposed = sa.and_(e.backfilled.is_(True), e.privacy_class != "private")
    owners = [row[0] for row in conn.execute(sa.select(e.user_id).where(exposed).distinct())]
    for owner in owners:
        metadata = conn.execute(
            sa.select(_USERS.c.metadata).where(_USERS.c.user_id == owner)
        ).scalar()
        if _agreed(metadata):
            continue
        mine = e.user_id.is_(None) if owner is None else e.user_id == owner
        batch = sa.select(e.episode_id).where(exposed, mine).limit(_BATCH)
        while ids := conn.execute(batch).scalars().all():
            conn.execute(
                _EPISODES.update().where(e.episode_id.in_(ids)).values(privacy_class="private")
            )


def _own_transactions(op):
    """Outside the migration's transaction, which SQLite has no use for."""
    on_postgresql = op.get_bind().dialect.name == "postgresql"
    return op.get_context().autocommit_block() if on_postgresql else nullcontext()


def _drop_unfinished_indexes(op) -> None:
    """An interrupted concurrent build leaves an index that exists but checks nothing."""
    conn = op.get_bind()
    if conn.dialect.name != "postgresql":
        return
    unfinished = set(conn.execute(sa.text(
        "SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid WHERE NOT i.indisvalid"
    )).scalars())
    for name, table, *_ in _INDEXES:
        if name in unfinished:
            op.drop_index(name, table_name=table, postgresql_concurrently=True)


def upgrade(op) -> None:
    conn = op.get_bind()
    present = {column["name"] for column in sa.inspect(conn).get_columns("evolution_releases")}
    for name in _COLUMNS:
        if name not in present:
            op.add_column("evolution_releases", sa.Column(name, sa.DateTime(timezone=True)))
    # The last change of a live or ramping release was its last step; it was reachable from creation.
    conn.execute(sa.text(
        "UPDATE evolution_releases SET stage_started_at = COALESCE(updated_at, created_at), "
        "exposed_at = CASE WHEN stage IN ('canary', 'active') THEN created_at END "
        "WHERE stage_started_at IS NULL"
    ))
    # Double activations left several in flight; they all wrote the same skill, so the newest counts.
    conn.execute(sa.text(
        f"UPDATE evolution_releases SET stage = 'rejected' WHERE {_IN_FLIGHT} AND EXISTS ("
        "SELECT 1 FROM evolution_releases newer WHERE newer.target_kind = evolution_releases.target_kind "
        "AND newer.target_asset_id = evolution_releases.target_asset_id "
        f"AND newer.{_IN_FLIGHT} AND (newer.created_at > evolution_releases.created_at OR "
        "(newer.created_at = evolution_releases.created_at AND newer.release_id > evolution_releases.release_id)))"
    ))
    # Each batch commits on its own, and the indexes are built without blocking writes.
    with _own_transactions(op):
        _make_private(op.get_bind())
        with without_lock_timeout(op.get_bind()):
            _drop_unfinished_indexes(op)
            for name, table, columns, unique, where in _INDEXES:
                op.create_index(
                    name, table, columns, unique=unique, if_not_exists=True, postgresql_concurrently=True,
                    postgresql_where=sa.text(where), sqlite_where=sa.text(where),
                )


def downgrade(op) -> None:
    """Episodes stay private: which ones were shared by mistake is not worth restoring."""
    with _own_transactions(op), without_lock_timeout(op.get_bind()):
        for name, table, *_ in _INDEXES:
            op.drop_index(name, table_name=table, if_exists=True, postgresql_concurrently=True)
    for name in reversed(_COLUMNS):
        op.drop_column("evolution_releases", name)
