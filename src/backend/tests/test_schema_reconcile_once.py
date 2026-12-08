"""The app lifespan skips a schema reconcile the CLI launcher just did in this process."""

import asyncio

import core.db.engine as db_engine
from api.startup import bootstrap
from core.harness.registry import schema_lifecycle
from sqlalchemy import Column, Integer, Table


def _count_init_db(monkeypatch):
    calls = []
    monkeypatch.setattr(db_engine, "init_db", lambda: calls.append(1))
    monkeypatch.setattr(db_engine, "DATABASE_URL", "sqlite:///reconcile-once.db")
    return calls


def test_lifespan_reconciles_when_the_launcher_did_not(monkeypatch):
    monkeypatch.setattr(db_engine, "_reconciled_schema", None)
    calls = _count_init_db(monkeypatch)

    asyncio.run(bootstrap._startup_ensure_tables())

    assert calls == [1]


def test_lifespan_skips_the_schema_the_launcher_reconciled(monkeypatch):
    monkeypatch.setattr(db_engine, "_reconciled_schema", None)
    db_engine.remember_reconciled_schema()
    calls = _count_init_db(monkeypatch)

    asyncio.run(bootstrap._startup_ensure_tables())

    assert calls == []


def test_new_models_or_schema_hooks_after_the_launcher_reconcile_again(monkeypatch):
    monkeypatch.setattr(db_engine, "_reconciled_schema", None)
    db_engine.remember_reconciled_schema()
    calls = _count_init_db(monkeypatch)
    callbacks = dict(schema_lifecycle.registration_state().callbacks)
    monkeypatch.setattr(
        schema_lifecycle.registration_state(), "callbacks", {**callbacks, "late_hook": lambda: None}
    )

    asyncio.run(bootstrap._startup_ensure_tables())
    assert calls == [1]

    monkeypatch.setattr(schema_lifecycle.registration_state(), "callbacks", callbacks)
    late = Table("late_model_table", db_engine.Base.metadata, Column("id", Integer, primary_key=True))
    try:
        asyncio.run(bootstrap._startup_ensure_tables())
    finally:
        db_engine.Base.metadata.remove(late)
    assert calls == [1, 1]
