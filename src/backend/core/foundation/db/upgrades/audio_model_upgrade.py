"""Widen audio provider types for Alembic and existing desktop SQLite databases."""

from core.foundation.db.upgrades._sqlite_ddl import alembic_ops
from sqlalchemy import inspect

AUDIO_TYPES = "provider_type IN ('chat', 'embedding', 'reranker', 'audio')"


def upgrade_audio_model_type(connection):
    inspector = inspect(connection)
    if not inspector.has_table("model_providers"):
        return
    current = next(
        (
            item
            for item in inspector.get_check_constraints("model_providers")
            if item.get("name") == "model_providers_type_check"
        ),
        None,
    )
    if current and "'audio'" in current["sqltext"]:
        return
    if (
        connection.dialect.name == "sqlite"
        and connection.exec_driver_sql("PRAGMA foreign_keys").scalar()
    ):
        raise RuntimeError(
            "Audio schema upgrade requires SQLite foreign_keys=OFF before the migration transaction"
        )
    with alembic_ops(connection).batch_alter_table("model_providers") as batch:
        if current:
            batch.drop_constraint("model_providers_type_check", type_="check")
        batch.create_check_constraint("model_providers_type_check", AUDIO_TYPES)


def reconcile_audio_model_type(engine):
    with engine.begin() as connection:
        upgrade_audio_model_type(connection)
