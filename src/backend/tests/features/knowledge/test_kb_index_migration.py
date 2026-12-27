"""The migration builds what the models declare, on data that already breaks the new rule, and can run again."""
from __future__ import annotations

import importlib.util
import os
import re
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex

from features.knowledge.models import KBDocument, KBWikiPage
from features.marketplace.models import McpMarketSubmission

_ROOT = Path(__file__).resolve().parents[5]
_MIGRATIONS = [path for path in (
    _ROOT / "src/backend/alembic/versions/fixknowledge01_kb_market_indexes.py",
    _ROOT / "ce/overlay/src/backend/alembic/versions/ce_fixknowledge01_kb_market_indexes.py",
    _ROOT / "src/backend/alembic/versions/ce_fixknowledge01_kb_market_indexes.py",  # in the CE tree
) if path.exists()]
_TABLES = (KBDocument.__table__, KBWikiPage.__table__, McpMarketSubmission.__table__)
_GIN = ("title_trgm", "fulltext", "chunk_refs", "source_refs")


def _migration(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(engine, step):
    with engine.connect() as connection:
        context = MigrationContext.configure(connection)
        with Operations.context(context), context.begin_transaction():
            step()
        connection.commit()


@pytest.fixture(params=["sqlite", "postgresql"])
def database(request, tmp_path):
    """The three tables as they were before, with two pending applications for one server."""
    if request.param == "sqlite":
        engine = create_engine(f"sqlite:///{tmp_path}/m.db")
        json_type = "JSON"
    else:
        url = os.environ.get("TEST_POSTGRES_URL")
        if not url:
            pytest.skip("TEST_POSTGRES_URL is required for the PostgreSQL half")
        engine = create_engine(url, connect_args={"options": "-c search_path=kb_index_migration,public"})
        json_type = "JSONB"
        with engine.begin() as db:
            db.execute(text("DROP SCHEMA IF EXISTS kb_index_migration CASCADE"))
            db.execute(text("CREATE SCHEMA kb_index_migration"))
    with engine.begin() as db:
        db.execute(text("CREATE TABLE kb_documents (document_id TEXT, uploaded_at TIMESTAMP, "
                        "indexing_status TEXT, deleted_at TIMESTAMP)"))
        db.execute(text(f"CREATE TABLE kb_wiki_pages (title TEXT, content TEXT, chunk_refs {json_type}, "
                        f"source_refs {json_type})"))
        db.execute(text("CREATE TABLE mcp_market_submissions (submission_id TEXT, source_server_id TEXT, "
                        "owner_user_id TEXT, status TEXT, created_at TIMESTAMP, deleted_at TIMESTAMP)"))
        for name, server, day in (("old", "a", 1), ("new", "a", 2), ("other", "b", 1)):
            db.execute(text(f"INSERT INTO mcp_market_submissions VALUES ('{name}', '{server}', 'u', 'pending', "
                            f"'2026-12-0{day}', NULL)"))
        if request.param == "postgresql":
            for name in _GIN[2:]:
                db.execute(text(f"CREATE INDEX idx_kb_wiki_pages_{name} ON kb_wiki_pages USING gin ({name} jsonb_path_ops)"))
    yield engine
    if request.param == "postgresql":
        with engine.begin() as db:
            db.execute(text("DROP SCHEMA kb_index_migration CASCADE"))
    engine.dispose()


def _indexes(engine):
    query = ("SELECT name FROM sqlite_master WHERE type = 'index'" if engine.dialect.name == "sqlite"
             else "SELECT indexname FROM pg_indexes WHERE schemaname = 'kb_index_migration'")
    with engine.connect() as db:
        return {name for (name,) in db.execute(text(query))}


@pytest.mark.parametrize("path", _MIGRATIONS, ids=lambda path: path.stem)
def test_upgrade_twice_and_back(database, path):
    migration = _migration(path)
    created = {"idx_kb_documents_index_queue", "uq_mcp_market_submissions_pending"}
    for _ in range(2):
        _run(database, migration.upgrade)
        assert _indexes(database) == created
    with database.connect() as db:
        rows = dict(db.execute(text("SELECT submission_id, status FROM mcp_market_submissions")).all())
    assert rows == {"old": "withdrawn", "new": "pending", "other": "pending"}
    if path.stem.startswith("ce_") or database.dialect.name == "sqlite":
        _run(database, migration.downgrade)
        assert _indexes(database).isdisjoint(created)


@pytest.mark.parametrize("path", _MIGRATIONS, ids=lambda path: path.stem)
def test_the_models_declare_the_same_indexes(path):
    def plain(sql):
        return re.sub(r"\s+", " ", str(sql)).strip()

    declared = {index.name: plain(CreateIndex(index).compile(dialect=postgresql.dialect()))
                for table in _TABLES for index in table.indexes}
    for name, kind, target in _migration(path)._CREATED:
        assert declared[name] == plain(f"CREATE {kind} {name} ON {target}")
