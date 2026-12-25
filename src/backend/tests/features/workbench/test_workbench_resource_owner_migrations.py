"""CE resource-owner migration on an isolated SQLite table."""
import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.exc import IntegrityError

SOURCE = Path(__file__).resolve().parents[5]
INSERT = (
    "INSERT INTO plugin_resources (resource_id, chat_id, status, application_key, instance_id) "
    "VALUES (:id, :chat, 'active', :app, :instance)"
)


def migration():
    path = SOURCE / "ce/overlay/src/backend/alembic/versions/ce_0026_workbench_resource_owner.py"
    if not path.is_file():
        path = SOURCE / "src/backend/alembic/versions/ce_0026_workbench_resource_owner.py"
    spec = importlib.util.spec_from_file_location("ce_owner_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "ce_0026"
    assert module.down_revision == "ce_0025"
    return module


def invoke(bind, method):
    with Operations.context(MigrationContext.configure(bind)):
        getattr(migration(), method)()
    bind.commit()


def insert(bind, identity, chat, app, instance):
    row = {"id": identity, "chat": chat, "app": app, "instance": instance}
    bind.execute(sa.text(INSERT), row)


def test_owner_migration_keeps_data_and_rejects_invalid_owners():
    with sa.create_engine("sqlite://").connect() as bind:
        bind.exec_driver_sql(
            "CREATE TABLE plugin_resources (resource_id VARCHAR(64) PRIMARY KEY, "
            "chat_id VARCHAR(128) NOT NULL, status VARCHAR(16) NOT NULL)"
        )
        bind.exec_driver_sql("INSERT INTO plugin_resources VALUES ('old', 'old-chat', 'active')")
        bind.commit()
        invoke(bind, "upgrade")
        insert(bind, "app", None, "plugin:probe", "instance")
        for chat, app, instance in [
            (None, None, None),
            ("chat", "plugin:probe", "instance"),
            (None, "", "instance"),
            (None, "plugin:probe", ""),
            ("", None, None),
        ]:
            with pytest.raises(IntegrityError), bind.begin_nested():
                insert(bind, "invalid", chat, app, instance)
        bind.commit()
        invoke(bind, "upgrade")
        with pytest.raises(RuntimeError, match="Export application resource records"):
            invoke(bind, "downgrade")
        bind.rollback()
        rows = "SELECT resource_id, chat_id FROM plugin_resources ORDER BY resource_id"
        assert bind.exec_driver_sql(rows).fetchall() == [("app", None), ("old", "old-chat")]

        bind.exec_driver_sql("DELETE FROM plugin_resources WHERE resource_id = 'app'")
        bind.commit()
        invoke(bind, "downgrade")
        columns = {c["name"]: c for c in sa.inspect(bind).get_columns("plugin_resources")}
        assert columns["chat_id"]["nullable"] is False
        assert not {"application_key", "instance_id", "request_digest"} & columns.keys()
        assert bind.exec_driver_sql(rows).fetchall() == [("old", "old-chat")]
