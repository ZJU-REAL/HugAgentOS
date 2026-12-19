"""A tool change one chat's connection detects refreshes the listing every chat builds from."""
import pytest

from core.llm.mcp import chat_sessions, discovery
from core.llm.mcp.discovery import discover_for_run
from tests.llm.test_mcp_chat_connections import _scope, _turn
from tests.llm.test_mcp_discovery_policy import _cfg, _library, _sent
from tests.llm.test_mcp_parallel_execution import probe_server


@pytest.fixture(autouse=True)
async def _fresh_state(monkeypatch):
    monkeypatch.setattr("core.db.capability_revision.current_revision", lambda: "rev-1")
    discovery.reset()
    yield
    await chat_sessions.close_chat()
    discovery.reset()


async def _assemble(url, chat):
    cfg = _cfg(url, headers={"X-Current-User-Id": "alice", "X-Chat-Id": chat})
    resource = await discover_for_run("library", cfg, user="alice", scope=_scope(chat))
    await resource.close()
    return resource


@pytest.mark.asyncio
async def test_a_change_seen_by_one_chat_reaches_a_chat_without_a_connection():
    server = _library()
    async with probe_server(server) as (url, _):
        await _turn(url, chat="chat-1")  # chat-1 keeps a connection
        before, sent = await _sent(lambda: _assemble(url, "chat-2"))
        assert sent == [] and "renew" not in {t.name for t in before.tools}

        @server.tool()
        def renew(title: str) -> str:  # added without a list_changed notification
            return "renewed " + title

        # chat-1's next turn re-checks its open connection, finds the change and relists.
        await _turn(url, chat="chat-1")
        after, sent = await _sent(lambda: _assemble(url, "chat-2"))
        assert sent == [] and "renew" in {t.name for t in after.tools}


@pytest.mark.asyncio
async def test_a_change_seen_by_a_deferred_connection_reaches_other_chats():
    server = _library()
    async with probe_server(server) as (url, _):
        await _assemble(url, "chat-0")  # lists the server once
        stale = await discover_for_run("library", _cfg(url, headers={"X-Current-User-Id": "alice"}),
                                       user="alice")

        @server.tool()
        def renew(title: str) -> str:
            return "renewed " + title

        try:
            await {t.name: t for t in stale.tools}["lookup"](title="Dune")  # connects, sees the change
        finally:
            await stale.close()
        after, sent = await _sent(lambda: _assemble(url, "chat-9"))
        assert sent == [] and "renew" in {t.name for t in after.tools}
