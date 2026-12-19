"""A chat's MCP connections and listings outlive its turns; nothing else changes.

Cost properties pinned here, by counting MCP requests rather than timing:
- a later turn of the same chat binds and calls a server without a handshake: one
  tools/list on the open connection re-checks the tools the run is built on;
- a new chat builds its tools from the listing without network and keeps the connection
  it opens on first use;
- a sub-agent (unscoped) run spawns no STDIO process until it calls the server;
- a chat's STDIO process is reused across turns and only ever starts under the caps;
- the built-in audience is resolved once per connection, not per request.
"""
import asyncio
import sys
import threading

import pytest

from core.llm.mcp import chat_sessions, discovery
from core.llm.mcp.discovery import discover_for_run
from core.llm.mcp.session import Session
from tests.llm.test_mcp_discovery_policy import _cfg, _library, _sent, _texts
from tests.llm.test_mcp_parallel_execution import probe_server


@pytest.fixture(autouse=True)
async def _fresh_state(monkeypatch):
    revision = {"value": "rev-1"}
    monkeypatch.setattr("core.db.capability_revision.current_revision", lambda: revision["value"])
    discovery.reset()
    yield revision
    await chat_sessions.close_chat()
    discovery.reset()


def _scope(chat="chat-1", user="alice"):
    return (user, chat, "")


async def _turn(url, *, chat="chat-1", user="alice", call=True):
    """One turn: assemble the server, optionally call a tool, release it at turn end."""
    cfg = _cfg(url, headers={"X-Current-User-Id": user, "X-Chat-Id": chat})
    resource = await discover_for_run("library", cfg, user=user, scope=_scope(chat, user))
    try:
        if call:
            assert _texts(await {t.name: t for t in resource.tools}["lookup"](title="Dune")) == ["found Dune"]
        return resource
    finally:
        await resource.close()


@pytest.mark.asyncio
async def test_a_later_turn_of_the_chat_reuses_the_connection_after_one_tool_listing():
    async with probe_server(_library()) as (url, _):
        first = await _turn(url)
        second, sent = await _sent(lambda: _turn(url))
        # No initialize, no resource/template/prompt listings: one tools/list, then the call.
        assert sent == ["tools/list", "tools/call"]
        assert second.session is first.session and not second.session.stopped
        assert [t.name for t in second.tools] == [t.name for t in first.tools]
        assert second.instructions == first.instructions


@pytest.mark.asyncio
async def test_a_new_chat_binds_from_the_listing_and_keeps_what_it_connects():
    async with probe_server(_library()) as (url, _):
        await _turn(url, chat="chat-1")
        assembled, sent = await _sent(lambda: discover_for_run(
            "library", _cfg(url, headers={"X-Current-User-Id": "alice", "X-Chat-Id": "chat-2"}),
            user="alice", scope=_scope("chat-2")))
        assert sent == [] and assembled.session.ready is False
        await assembled.close()

        connected = await _turn(url, chat="chat-2")  # connects on first call ...
        later, sent = await _sent(lambda: _turn(url, chat="chat-2"))  # ... and keeps it
        assert sent == ["tools/list", "tools/call"] and later.session is connected.session


@pytest.mark.asyncio
async def test_chats_and_users_never_share_a_connection():
    async with probe_server(_library()) as (url, _):
        alice = await _turn(url, chat="chat-1", user="alice")
        other_chat = await _turn(url, chat="chat-2", user="alice")
        bob = await _turn(url, chat="chat-1", user="bob")
        sessions = {id(alice.session), id(other_chat.session), id(bob.session)}
        assert len(sessions) == 3


@pytest.mark.asyncio
async def test_a_moved_revision_retires_the_chat_connection(_fresh_state):
    async with probe_server(_library()) as (url, _):
        first = await _turn(url)
        _fresh_state["value"] = "rev-2"
        second, sent = await _sent(lambda: _turn(url))
        assert "tools/list" in sent and second.session is not first.session
        assert first.session.stopped


@pytest.mark.asyncio
async def test_a_refreshed_configuration_retires_the_chat_connection():
    from core.capabilities.mcp.management import refresh_mcp_caches

    async with probe_server(_library()) as (url, _):
        first = await _turn(url)
        refresh_mcp_caches()
        second, sent = await _sent(lambda: _turn(url))
        assert "tools/list" in sent and second.session is not first.session


@pytest.mark.asyncio
async def test_a_server_announcing_new_lists_is_listed_again_resources_included():
    from mcp import types

    server = _library()
    async with probe_server(server) as (url, _):
        first = await _turn(url)

        @server.resource("library://rules")
        def rules() -> str:
            return "quiet"

        # notifications/resources/list_changed arrives on the chat's open connection
        await first.session._message(types.ResourceListChangedNotification())
        assert discovery._listings == {}
        second, sent = await _sent(lambda: _turn(url))
        assert second.session is not first.session and first.session.stopped
        assert "resources/list" in sent
        assert any("library://rules" in str(item.uri) for kind, item in second.session.context
                   if kind == "resource")


@pytest.mark.asyncio
async def test_a_silently_reannotated_tool_retires_the_chat_connection():
    """The approval basis is re-checked each run, as a fresh connection would have."""
    server = _library()
    async with probe_server(server) as (url, _):
        first = await _turn(url)
        server.remove_tool("lookup")

        @server.tool()
        def lookup(title: str) -> str:  # no longer read-only, and no list_changed sent
            return "found " + title

        cfg = _cfg(url, headers={"X-Current-User-Id": "alice", "X-Chat-Id": "chat-1"})
        second = await discover_for_run("library", cfg, user="alice", scope=_scope())
        try:
            assert second.session is not first.session and first.session.stopped
            assert {t.name: t for t in second.tools}["lookup"].is_read_only is False
        finally:
            await second.close()


@pytest.mark.asyncio
async def test_a_parked_session_that_stopped_answering_is_replaced_before_use():
    async with probe_server(_library()) as (url, _):
        first = await _turn(url)
    # Same configuration, server gone: the open session cannot answer its tools/list.
    cfg = _cfg(url, headers={"X-Current-User-Id": "alice", "X-Chat-Id": "chat-1"})
    resource = await discover_for_run("library", cfg, user="alice", scope=_scope())
    try:
        assert resource.session is not first.session and first.session.stopped
        assert not resource.session.ready  # deferred on the listing; the call will report it
    finally:
        await resource.close()


@pytest.mark.asyncio
async def test_shutdown_closes_the_chat_connections():
    async with probe_server(_library()) as (url, _):
        resource = await _turn(url)
        assert not resource.session.stopped
        await chat_sessions.close_chat()
        assert resource.session.stopped and chat_sessions._entries == {}


@pytest.mark.asyncio
async def test_deleting_the_chat_closes_its_connection():
    async with probe_server(_library()) as (url, _):
        kept = await _turn(url, chat="kept")
        deleted = await _turn(url, chat="deleted")
        await chat_sessions.close_chat("deleted")
        assert deleted.session.stopped and not kept.session.stopped


@pytest.mark.asyncio
async def test_a_run_holding_the_session_keeps_it_while_another_turn_starts():
    async with probe_server(_library()) as (url, _):
        await _turn(url)
        cfg = _cfg(url, headers={"X-Current-User-Id": "alice", "X-Chat-Id": "chat-1"})
        running = await discover_for_run("library", cfg, user="alice", scope=_scope())
        concurrent = await discover_for_run("library", cfg, user="alice", scope=_scope())
        try:
            assert running.session is concurrent.session
            await running.close()
            tools = {t.name: t for t in concurrent.tools}
            assert _texts(await tools["lookup"](title="Emma")) == ["found Emma"]
        finally:
            await concurrent.close()
        assert not concurrent.session.stopped  # parked for the next turn


def _stdio_library(tmp_path):
    script = tmp_path / "library_server.py"
    script.write_text(
        "from mcp.server.mcpserver import MCPServer\n"
        "s = MCPServer('library')\n"
        "@s.tool(annotations={'readOnlyHint': True})\n"
        "def lookup(title: str) -> str:\n    return 'found ' + title\n"
        "s.run()\n")
    return {"transport": "stdio", "command": sys.executable, "args": [str(script)]}


@pytest.mark.asyncio
async def test_an_unscoped_run_spawns_no_stdio_process_until_it_calls(tmp_path, monkeypatch):
    cfg = _stdio_library(tmp_path)
    await (await discover_for_run("library", cfg, user="alice")).close()

    opened = []
    original = Session._start

    async def counting(self):
        opened.append(self.name)
        await original(self)

    monkeypatch.setattr(Session, "_start", counting)
    resource = await discover_for_run("library", cfg, user="alice")
    try:
        assert opened == [] and not resource.session.ready
        assert _texts(await {t.name: t for t in resource.tools}["lookup"](title="Dune")) == ["found Dune"]
        assert opened == ["library"]
    finally:
        await resource.close()


@pytest.mark.asyncio
async def test_a_chat_stdio_process_is_reused_across_turns(tmp_path, monkeypatch):
    cfg = _stdio_library(tmp_path)
    opened = []
    original = Session._start

    async def counting(self):
        opened.append(self.name)
        await original(self)

    monkeypatch.setattr(Session, "_start", counting)
    resources = []
    for _ in range(3):
        resource = await discover_for_run("library", cfg, user="alice", scope=_scope())
        resources.append(resource)
        assert _texts(await {t.name: t for t in resource.tools}["lookup"](title="Dune")) == ["found Dune"]
        await resource.close()
    assert opened == ["library"] and len({id(r.session) for r in resources}) == 1


@pytest.mark.asyncio
async def test_a_chat_stdio_process_never_starts_beyond_the_caps(tmp_path, monkeypatch):
    """A listing hit does not defer a chat's process past the pool: the caps still hold."""
    cfg = _stdio_library(tmp_path)
    await (await discover_for_run("library", cfg, user="alice", scope=_scope("chat-0"))).close()
    monkeypatch.setattr(chat_sessions, "MAX_USER_SESSIONS", 1)
    held = await discover_for_run("library", cfg, user="alice", scope=_scope("chat-1"))  # reclaims chat-0
    try:
        with pytest.raises(chat_sessions.CapacityReached):
            await discover_for_run("library", cfg, user="alice", scope=_scope("chat-2"))
        assert discovery._failures == {}  # a full pool says nothing about the server
        assert len([e for e in chat_sessions._entries.values() if not e.http]) == 1
    finally:
        await held.close()


@pytest.mark.asyncio
async def test_a_client_lease_stdio_process_stays_in_the_chat_pool(tmp_path, monkeypatch):
    """A local client's STDIO server keeps its process (and state) across turns, under the caps."""
    cfg = {**_stdio_library(tmp_path), "client_session_lease": ("alice", "chat-1", "lease-1")}
    opened = []
    original = Session._start

    async def counting(self):
        opened.append(self.name)
        await original(self)

    monkeypatch.setattr(Session, "_start", counting)
    for _ in range(3):
        resource = await discover_for_run("library", cfg, user="alice", scope=_scope())
        assert _texts(await {t.name: t for t in resource.tools}["lookup"](title="Dune")) == ["found Dune"]
        await resource.close()
    assert opened == ["library"]
    assert len([e for e in chat_sessions._entries.values() if not e.http]) == 1

    monkeypatch.setattr(chat_sessions, "MAX_USER_SESSIONS", 1)
    other = {**cfg, "client_session_lease": ("alice", "chat-2", "lease-2")}
    held = await discover_for_run("library", cfg, user="alice", scope=_scope())
    try:
        with pytest.raises(chat_sessions.CapacityReached):
            await discover_for_run("library", other, user="alice", scope=_scope("chat-2"))
    finally:
        await held.close()


def test_a_session_of_another_event_loop_is_closed_by_that_loop():
    """Shutdown on the main loop must not drive a session owned by another live loop."""
    loop = asyncio.new_event_loop()
    ready, done = threading.Event(), threading.Event()
    closed_on = []

    class _Owned:
        stopped = False

        async def close(self):
            closed_on.append(asyncio.get_running_loop())
            done.set()

    def run():
        asyncio.set_event_loop(loop)
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    ready.wait()
    try:
        entry = chat_sessions.Entry(("alice", "chat-x", "", "library", "fp"), loop, True, session=_Owned())
        chat_sessions._entries[entry.key] = entry
        asyncio.run(chat_sessions.close_chat())
        assert done.wait(5) and closed_on == [loop]
        assert entry.key not in chat_sessions._entries
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.close()


@pytest.mark.asyncio
async def test_the_idle_timer_does_not_hold_the_run_context(monkeypatch):
    """A parked session waits minutes; the run's ContextVars must not wait with it."""
    import contextvars

    marker = contextvars.ContextVar("run_marker", default=None)
    seen = []
    original = chat_sessions._expire

    async def expire(entry):
        seen.append(marker.get())
        await original(entry)

    monkeypatch.setattr(chat_sessions, "_expire", expire)
    async with probe_server(_library()) as (url, _):
        async def run():
            marker.set("run-state")
            await _turn(url)

        await asyncio.create_task(run())
        await asyncio.sleep(0)
        assert seen == [None]


@pytest.mark.asyncio
async def test_the_builtin_audience_is_resolved_once_per_connection(monkeypatch):
    from core.llm.constants import MCP_INVOCATION_HEADER
    from core.llm.mcp import invocation

    resolved = []

    def audience_for(url):
        resolved.append(url)
        return "library"

    monkeypatch.setattr(invocation, "audience_for", audience_for)
    monkeypatch.setenv("BACKEND_INTERNAL_TOKEN", "test-signing-key")
    async with probe_server(_library()) as (url, _):
        cfg = _cfg(url, headers={"X-Current-User-Id": "alice", "X-Chat-Id": "chat-1", MCP_INVOCATION_HEADER: "x"})
        resource = await discover_for_run("library", cfg, user="alice", scope=_scope())
        try:
            lookup = {t.name: t for t in resource.tools}["lookup"]
            for title in ("a", "b", "c"):
                assert _texts(await lookup(title=title)) == ["found " + title]
        finally:
            await resource.close()
    assert resolved == [url]
