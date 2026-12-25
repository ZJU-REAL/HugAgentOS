"""The app lifespan skips a schema reconcile the CLI launcher just did in this process."""

import asyncio

import core.db.engine as db_engine
import pytest
from api.startup import bootstrap
from core.harness.registry import schema_lifecycle
from sqlalchemy import Column, Integer, Table


@pytest.fixture
def reconciles(monkeypatch):
    calls = []
    monkeypatch.setattr(db_engine, "init_db", lambda: calls.append(1))
    monkeypatch.setattr(db_engine, "DATABASE_URL", "sqlite:///reconcile-once.db")
    monkeypatch.setattr(db_engine, "_reconciled_schema", None)

    def start():
        calls.clear()
        asyncio.run(bootstrap._startup_ensure_tables())
        return len(calls)

    return start


def test_lifespan_reconciles_only_when_the_launcher_did_not(reconciles):
    assert reconciles() == 1
    db_engine.remember_reconciled_schema()
    assert reconciles() == 0


def test_new_models_or_schema_hooks_after_the_launcher_reconcile_again(reconciles, monkeypatch):
    db_engine.remember_reconciled_schema()
    state = schema_lifecycle.registration_state()
    with monkeypatch.context() as patch:
        patch.setattr(state, "callbacks", {**state.callbacks, "late_hook": lambda: None})
        assert reconciles() == 1

    late = Table("late_model_table", db_engine.Base.metadata, Column("id", Integer, primary_key=True))
    try:
        assert reconciles() == 1
    finally:
        db_engine.Base.metadata.remove(late)
