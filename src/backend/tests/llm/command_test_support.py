"""Isolated ledger state for process-tool integration tests."""

import core.sandbox.commands.runtime as command_runtime
import pytest
from core.db.models import ChatSession, UserShadow
from core.sandbox.commands import store
from tests.db_support import file_engine, session_factory


@pytest.fixture
async def command_tool_state(tmp_path, monkeypatch):
    from core.llm.ports import process_state

    engine = file_engine(tmp_path / "tool-commands.db")
    factory = session_factory(engine)
    with factory() as db:
        for user, chat in (("user-1", "chat-1"), ("pin-user", "pin-chat")):
            db.add(UserShadow(user_id=user, username=user))
            db.flush()
            db.add(ChatSession(chat_id=chat, user_id=user, title="test"))
        db.commit()
    monkeypatch.setattr(store, "SessionLocal", factory)
    runtime = command_runtime.CommandRuntime()
    monkeypatch.setattr(command_runtime, "runtime", runtime)
    monkeypatch.setattr(process_state(), "commands", runtime)
    yield factory
    await runtime.shutdown()
    engine.dispose()
