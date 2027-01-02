"""Shared maintenance discovers other workers and snapshot deletion is conditional."""
import asyncio
import time
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from core.foundation.db.models import Base, ChatSandboxSnapshot
from core.foundation.infra.time import utc_now
from core.workspace.sandbox.providers.opensandbox.connection import Controller
from core.workspace.sandbox.providers.opensandbox.provider import OpenSandboxProvider
from core.workspace.sandbox.sessions import registry


async def test_missing_binding_does_not_block_other_worker_session(monkeypatch):
    monkeypatch.setattr(registry, "bindings", AsyncMock(return_value=[
        ("missing", "gone", 0), ("other-worker", "live", 0)]))
    monkeypatch.setattr(registry, "lookup", AsyncMock(side_effect=["gone", "live"]))
    forget = AsyncMock()
    monkeypatch.setattr(registry, "forget", forget)
    response = SimpleNamespace(status_code=200, json=lambda: {"metadata": {}},
                               raise_for_status=lambda: None)
    missing = SimpleNamespace(status_code=404, json=lambda: {"code": "DOCKER::SANDBOX_NOT_FOUND"})
    client = SimpleNamespace(get=AsyncMock(side_effect=[missing, response]))
    provider = object.__new__(OpenSandboxProvider)
    provider._sessions = {}
    provider._controller = Controller("http://controller", "", 5)
    provider._controller._client = client
    provider._get_session_lock = AsyncMock(side_effect=lambda _: asyncio.Lock())
    session = SimpleNamespace(last_active_ts=time.monotonic())
    provider._attach_session = AsyncMock(return_value=session)
    await provider._discover_idle_sessions()
    forget.assert_awaited_once_with("missing", "gone")
    assert provider._sessions["other-worker"] is session
    assert session.last_active_ts < time.monotonic() - 100


async def test_snapshot_gc_cannot_remove_concurrent_replacement(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'snap.sqlite'}")
    Base.metadata.create_all(engine, tables=[Base.metadata.tables["chat_sandbox_snapshots"]])
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr("core.foundation.db.engine.SessionLocal", factory)
    with factory() as db:
        db.add(ChatSandboxSnapshot(chat_id="chat", snapshot_id="old", sandbox_id="sandbox",
                                  expires_at=utc_now()-timedelta(hours=1)))
        db.commit()
    provider = object.__new__(OpenSandboxProvider)
    async def delete_remote(snapshot_id):
        with factory() as db:
            row = db.get(ChatSandboxSnapshot, "chat")
            row.snapshot_id = "new"
            row.expires_at = utc_now() + timedelta(days=1)
            db.commit()
    provider._controller = SimpleNamespace(delete_snapshot=delete_remote)
    await provider._snapshot_gc_once()
    with factory() as db:
        assert db.get(ChatSandboxSnapshot, "chat").snapshot_id == "new"
    engine.dispose()
