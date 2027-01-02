"""The legacy site storage is archived before removal and can be restored."""

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from core.foundation.db.upgrades.site_storage_retirement import digest
from sqlalchemy import JSON, Column, DateTime, MetaData, String, Table, inspect, select
from tests.features.hosted_apps.test_application_hosting import hosted  # noqa: F401

REVISION = Path(__file__).parents[3] / "alembic/versions/site05retire_remove_legacy_storage.py"


def _tables():
    metadata = MetaData()
    Table("sites", metadata, Column("site_id", String(64), primary_key=True))
    kv = Table(
        "site_kv",
        metadata,
        Column("site_id", String(64), primary_key=True),
        Column("k", String(64), primary_key=True),
        Column("v", String),
        Column("updated_at", DateTime(timezone=True)),
    )
    forms = Table(
        "site_submissions",
        metadata,
        Column("id", String(64), primary_key=True),
        Column("site_id", String(64)),
        Column("form_key", String),
        Column("payload", JSON),
        Column("client_ip", String),
        Column("created_at", DateTime(timezone=True)),
    )
    return metadata, kv, forms


def test_retirement_migration_archives_and_restores(hosted, tmp_path, monkeypatch):
    _, engine = hosted
    metadata, kv, forms = _tables()
    metadata.create_all(engine)
    timestamp = datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    site = {"site_id": "old-site"}
    form = {**site, "id": "form1", "form_key": "contact", "payload": {"message": "original"}}
    with engine.begin() as connection:
        connection.execute(metadata.tables["sites"].insert(), site)
        connection.execute(
            kv.insert(), {**site, "k": "settings", "v": "original", "updated_at": timestamp}
        )
        connection.execute(forms.insert(), {**form, "created_at": timestamp})

    def rows():
        with engine.connect() as connection:
            return {t.name: list(connection.execute(select(t)).mappings()) for t in (kv, forms)}

    def migrate(step):
        with engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                getattr(revision, step)()

    def retired():
        return not {"site_kv", "site_submissions"} & set(inspect(engine).get_table_names())

    spec = importlib.util.spec_from_file_location("retirement_revision", REVISION)
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    monkeypatch.setenv("SITE_STORAGE_BACKUP_DIR", str(tmp_path))
    original = rows()
    with pytest.raises(RuntimeError, match="Complete and verify"):
        migrate("upgrade")
    assert rows() == original

    plain = {name: [dict(row) for row in table] for name, table in original.items()}
    payload = json.loads(json.dumps(plain, default=lambda value: value.isoformat()))
    receipt = {"verified": True, "legacy_sha256": digest(payload), "sites": [site]}
    (tmp_path / "kv-to-sql-test").mkdir()
    (tmp_path / "kv-to-sql-test/receipt.json").write_text(json.dumps(receipt))
    migrate("upgrade")
    assert retired()
    archive = next(tmp_path.glob("site-storage-*.json"))
    assert archive.stat().st_mode & 0o777 == 0o600

    monkeypatch.setenv("SITE_STORAGE_RESTORE_FILE", str(archive))
    intact = archive.read_text()
    snapshot = json.loads(intact)
    assert snapshot["tables"]["site_kv"][0]["v"] == "original"
    snapshot["tables"]["site_kv"][0]["v"] = "tampered"
    archive.write_text(json.dumps(snapshot))
    with pytest.raises(RuntimeError, match="archive is invalid"):
        migrate("downgrade")
    assert retired()
    archive.write_text(intact)
    migrate("downgrade")
    assert rows() == original
