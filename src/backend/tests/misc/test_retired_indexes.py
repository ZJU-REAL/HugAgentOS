"""Retired indexes: gone from every database, and nothing they served lost its index."""

import sqlalchemy as sa
from core.foundation.db.engine import Base
from core.foundation.db.upgrades import data_repair, retired_indexes


def _index_names(engine, table):
    return {item["name"] for item in sa.inspect(engine).get_indexes(table)}


def _leading_columns(table):
    """Column lists an index, unique constraint or primary key of ``table`` starts with."""
    declared = [[c.name for c in index.columns] for index in table.indexes]
    declared += [
        [c.name for c in item.columns]
        for item in table.constraints
        if isinstance(item, (sa.UniqueConstraint, sa.PrimaryKeyConstraint))
    ]
    return declared


def test_every_retired_btree_is_still_served_by_a_wider_index():
    single = [
        (table, (column,))
        for _name, table, column, gin in (
            *retired_indexes._RETIRED,
            *retired_indexes._RETIRED_MODEL_SCHEMA,
        )
        if gin is None
    ]
    duplicates = [(table, columns) for _name, table, columns in retired_indexes._RETIRED_DUPLICATES]
    for table, columns in single + duplicates:
        served = _leading_columns(Base.metadata.tables[table])
        assert any(tuple(item[: len(columns)]) == columns for item in served), (table, columns)


def test_models_no_longer_declare_a_retired_index():
    retired = {
        entry[0]
        for entry in (
            *retired_indexes._RETIRED,
            *retired_indexes._RETIRED_DUPLICATES,
            *retired_indexes._RETIRED_MODEL_SCHEMA,
        )
    }
    declared = {index.name for table in Base.metadata.tables.values() for index in table.indexes}
    assert declared & retired == set()


def test_drop_and_restore_round_trip(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path}/indexes.db")
    Base.metadata.create_all(engine)
    before = {table: _index_names(engine, table) for table in Base.metadata.tables}
    with engine.begin() as conn:
        retired_indexes.restore_retired_indexes(conn, model_schema=True)
    assert "idx_chat_messages_tool_calls_gin" in _index_names(engine, "chat_messages")
    assert "ix_tool_call_logs_chat_id" in _index_names(engine, "tool_call_logs")
    with engine.begin() as conn:
        retired_indexes.drop_retired_indexes(conn)
        retired_indexes.drop_retired_indexes(conn)  # already gone: still fine
    assert {table: _index_names(engine, table) for table in Base.metadata.tables} == before
    engine.dispose()


def test_an_existing_desktop_database_is_cleaned_once(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path}/desktop.db")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        retired_indexes.restore_retired_indexes(conn, model_schema=True)
        assert data_repair.run_data_repairs_once(conn) is True
    assert "idx_chat_messages_tool_calls_gin" not in _index_names(engine, "chat_messages")
    with engine.begin() as conn:
        assert data_repair.run_data_repairs_once(conn) is False
    engine.dispose()
