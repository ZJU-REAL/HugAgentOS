"""The migration's partial indexes and the models' declarations are the same indexes."""

import re

import sqlalchemy as sa
from core.foundation.db.engine import Base
from core.foundation.db.upgrades import polling_indexes
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex


def _plain(sql):
    return re.sub(r"\s+", " ", sql).strip().lower()


def test_models_declare_exactly_what_the_migration_creates():
    for name, table, columns, predicate in polling_indexes._POLLING_INDEXES:
        index = next(i for i in Base.metadata.tables[table].indexes if i.name == name)
        declared = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
        assert _plain(declared) == _plain(
            f"CREATE INDEX {name} ON {table} ({columns})"
            + (f" WHERE {predicate}" if predicate else "")
        )


def test_sqlite_gets_none_of_them(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path}/a.db")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        polling_indexes.create_polling_indexes(conn)
    present = {
        i["name"]
        for t in ("chat_messages", "command_tasks", "personal_front_turns")
        for i in sa.inspect(engine).get_indexes(t)
    }
    assert present.isdisjoint(entry[0] for entry in polling_indexes._POLLING_INDEXES)
    engine.dispose()
