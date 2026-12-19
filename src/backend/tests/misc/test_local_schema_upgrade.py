from __future__ import annotations

from sqlalchemy import create_engine, inspect, text

from core.db.local_schema_upgrade import reconcile_local_chat_sequences


def _legacy_db():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE chat_sessions ("
            "chat_id VARCHAR(64) PRIMARY KEY, user_id VARCHAR(64) NOT NULL)"
        )
        connection.exec_driver_sql(
            "CREATE TABLE chat_messages ("
            "message_id VARCHAR(64) PRIMARY KEY, chat_id VARCHAR(64) NOT NULL, "
            "role VARCHAR(20) NOT NULL, content TEXT NOT NULL, created_at TIMESTAMP)"
        )
        connection.execute(
            text("INSERT INTO chat_sessions (chat_id, user_id) VALUES (:chat, 'u')"),
            [{"chat": "a"}, {"chat": "b"}],
        )
        connection.execute(
            text(
                "INSERT INTO chat_messages "
                "(message_id, chat_id, role, content, created_at) "
                "VALUES (:message, :chat, 'user', :message, :created)"
            ),
            [
                {"message": "a2", "chat": "a", "created": "2026-01-02"},
                {"message": "a1", "chat": "a", "created": "2026-01-01"},
                {"message": "b1", "chat": "b", "created": "2026-01-01"},
            ],
        )
    return engine


def test_legacy_chat_sequences_are_backfilled_and_idempotent():
    engine = _legacy_db()

    first = reconcile_local_chat_sequences(engine)
    second = reconcile_local_chat_sequences(engine)

    assert first == {
        "columns": ["chat_messages.chat_seq", "chat_sessions.next_message_seq"],
        "backfills": ["chat_messages.chat_seq:3"],
        "indexes": ["ix_chat_messages_unsequenced", "uq_chat_messages_chat_seq"],
    }
    assert second == {"columns": [], "backfills": [], "indexes": []}
    with engine.connect() as connection:
        assert connection.execute(
            text(
                "SELECT message_id, chat_seq FROM chat_messages "
                "ORDER BY chat_id, chat_seq"
            )
        ).all() == [("a1", 1), ("a2", 2), ("b1", 1)]
        assert connection.execute(
            text("SELECT chat_id, next_message_seq FROM chat_sessions ORDER BY chat_id")
        ).all() == [("a", 3), ("b", 2)]
        assert "uq_chat_messages_chat_seq" in {
            item["name"] for item in inspect(connection).get_indexes("chat_messages")
        }


def test_newer_startup_repairs_messages_written_by_a_rollback_target():
    engine = _legacy_db()
    reconcile_local_chat_sequences(engine)
    with engine.begin() as connection:
        # A pre-chat_seq release can still insert while rollback is active.
        connection.exec_driver_sql(
            "INSERT INTO chat_messages "
            "(message_id, chat_id, role, content, created_at) "
            "VALUES ('a3', 'a', 'assistant', 'legacy', '2026-01-03')"
        )

    report = reconcile_local_chat_sequences(engine)

    assert report["backfills"] == ["chat_messages.chat_seq:1"]
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT chat_seq FROM chat_messages WHERE message_id = 'a3'")
        ).scalar_one() == 3
        assert connection.execute(
            text("SELECT next_message_seq FROM chat_sessions WHERE chat_id = 'a'")
        ).scalar_one() == 4


def _statements(engine):
    from sqlalchemy import event

    seen: list[str] = []
    event.listen(engine, "before_cursor_execute", lambda *args: seen.append(" ".join(args[2].split())))
    return seen


def test_a_sequenced_database_is_neither_scanned_nor_rewritten_on_start():
    engine = _legacy_db()
    reconcile_local_chat_sequences(engine)
    seen = _statements(engine)

    assert reconcile_local_chat_sequences(engine) == {"columns": [], "backfills": [], "indexes": []}

    data = [sql for sql in seen if "FROM chat_" in sql or sql.startswith(("UPDATE", "INSERT"))]
    assert data == ["SELECT 1 FROM chat_messages WHERE chat_seq IS NULL LIMIT 1"]
    with engine.connect() as connection:
        plan = " ".join(str(row[-1]) for row in connection.exec_driver_sql(
            "EXPLAIN QUERY PLAN " + data[0]))
    assert "SEARCH chat_messages USING COVERING INDEX ix_chat_messages_unsequenced" in plan


def _model_tables(engine, *, drop_probe=False):
    import core.db.models  # noqa: F401  registers every table
    from core.db.engine import Base

    tables = [Base.metadata.tables[name] for name in ("chat_sessions", "chat_messages")]
    Base.metadata.create_all(engine, tables=tables)
    if drop_probe:  # as a database built by an earlier release has it
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP INDEX ix_chat_messages_unsequenced")


def test_the_models_declare_the_probe_index_for_sqlite_only():
    """create_all (desktop) builds the same partial index the upgrade builds; PostgreSQL,
    whose chat_seq is NOT NULL, gets none from create_all (and none from alembic)."""
    from sqlalchemy import create_mock_engine

    engine = create_engine("sqlite:///:memory:")
    _model_tables(engine)
    with engine.connect() as connection:
        assert connection.exec_driver_sql(
            "SELECT sql FROM sqlite_master WHERE name = 'ix_chat_messages_unsequenced'"
        ).scalar_one() == "CREATE INDEX ix_chat_messages_unsequenced ON chat_messages (chat_seq) WHERE chat_seq IS NULL"

    import core.db.models  # noqa: F401
    from core.db.engine import Base

    ddl = []
    pg = create_mock_engine("postgresql://", lambda sql, *a, **k: ddl.append(str(sql.compile(dialect=pg.dialect))))
    Base.metadata.create_all(pg, tables=[Base.metadata.tables["chat_messages"]], checkfirst=False)
    assert any("idx_chat_messages_chat_seq" in sql for sql in ddl)
    assert not any("ix_chat_messages_unsequenced" in sql for sql in ddl)


def test_a_database_built_from_the_current_models_needs_no_repair():
    engine = create_engine("sqlite:///:memory:")
    _model_tables(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO chat_sessions (chat_id, user_id, title, next_message_seq, created_at, "
            "updated_at) VALUES ('a', 'u', 't', 9, '2026-01-01', '2026-01-01')"
        )

    assert reconcile_local_chat_sequences(engine) == {"columns": [], "backfills": [], "indexes": []}
    seen = _statements(engine)
    assert reconcile_local_chat_sequences(engine)["indexes"] == []
    assert not [sql for sql in seen if sql.startswith("UPDATE")]
    with engine.connect() as connection:
        # The cursor ahead of every message survives.
        assert connection.exec_driver_sql(
            "SELECT next_message_seq FROM chat_sessions"
        ).scalar_one() == 9


def test_a_populated_database_without_the_probe_index_is_not_repaired_again():
    """A database built by an earlier release gains the index alone: no rewrite."""
    engine = create_engine("sqlite:///:memory:")
    _model_tables(engine, drop_probe=True)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO chat_sessions (chat_id, user_id, title, next_message_seq, created_at, "
            "updated_at) VALUES ('a', 'u', 't', 3, '2026-01-01', '2026-01-01')"
        )
        connection.exec_driver_sql(
            "INSERT INTO chat_messages (message_id, chat_id, role, content, chat_seq, created_at) "
            "VALUES ('a1', 'a', 'user', 'hi', 1, '2026-01-01'), "
            "('a2', 'a', 'assistant', 'yo', 2, '2026-01-01')"
        )
    seen = _statements(engine)

    assert reconcile_local_chat_sequences(engine) == {
        "columns": [], "backfills": [], "indexes": ["ix_chat_messages_unsequenced"],
    }
    assert not [sql for sql in seen if sql.startswith("UPDATE") or "GROUP BY chat_id" in sql]
