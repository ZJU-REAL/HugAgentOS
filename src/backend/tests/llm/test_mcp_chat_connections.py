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
import contextvars
import threading
from contextlib import asynccontextmanager

import pytest
from core.agent.mcp import breaker, chat_sessions, discovery
from core.agent.mcp.discovery import discover_for_run
from core.agent.mcp.session import Session
from mcp import types
from tests.llm.mcp_test_support import (
    by_name,
    http_cfg,
    library,
    probe_server,
    sent_requests,
    stdio_server,
    texts,
)


@pytest.fixture(autouse=True)
async def revision(monkeypatch):
    current = {"value": "rev-1"}
    monkeypatch.setattr(
        "core.foundation.db.revisions.capability_revision.current_revision",
        lambda: current["value"],
    )
    discovery.reset()
    yield current
    await chat_sessions.close_chat()
    discovery.reset()


@asynccontextmanager
async def bound(target, *, chat="chat-1", user="alice"):
    """The library as one turn holds it; ``target`` is a URL or a config, no chat = unscoped."""
    cfg = target
    if isinstance(target, str):
        cfg = http_cfg(target, headers={"X-Current-User-Id": user, "X-Chat-Id": chat or ""})
    scope = {"scope": (user, chat, "")} if chat else {}
    resource = await discover_for_run("library", cfg, user=user, **scope)
    try:
        yield resource
    finally:
        await resource.close()


async def _lookup(resource, title="Dune"):
    assert texts(await by_name(resource)["lookup"](title=title)) == ["found " + title]


async def _turn(target, *, call=True, **kwargs):
    """One turn: assemble the server, optionally call a tool, release it at turn end."""
    async with sent_requests() as sent, bound(target, **kwargs) as resource:
        if call:
            await _lookup(resource)
    resource.sent = sent
    return resource


async def test_a_later_turn_of_the_chat_reuses_the_connection_after_one_tool_listing():
    async with probe_server(library()) as (url, _):
        first, second = await _turn(url), await _turn(url)
        # No initialize, no resource/template/prompt listings: one tools/list, then the call.
        assert second.sent == ["tools/list", "tools/call"]
        assert second.session is first.session and not second.session.stopped
        assert [t.name for t in second.tools] == [t.name for t in first.tools]
        assert second.instructions == first.instructions


async def test_a_new_chat_binds_from_the_listing_and_keeps_what_it_connects():
    async with probe_server(library()) as (url, _):
        await _turn(url, chat="chat-1")
        assembled = await _turn(url, chat="chat-2", call=False)
        assert assembled.sent == [] and assembled.session.ready is False
        connected = await _turn(url, chat="chat-2")  # connects on first call ...
        later = await _turn(url, chat="chat-2")  # ... and keeps it
        assert later.sent == ["tools/list", "tools/call"] and later.session is connected.session


async def test_chats_and_users_never_share_a_connection():
    async with probe_server(library()) as (url, _):
        owners = (("chat-1", "alice"), ("chat-2", "alice"), ("chat-1", "bob"))
        held = [await _turn(url, chat=chat, user=user) for chat, user in owners]
        assert len({id(resource.session) for resource in held}) == 3


@pytest.mark.parametrize("change", ["revision", "refresh"])
async def test_a_configuration_change_retires_the_chat_connection(revision, change):
    from core.capabilities.mcp.cache_refresh import refresh_mcp_caches

    async with probe_server(library()) as (url, _):
        first = await _turn(url)
        if change == "revision":
            revision["value"] = "rev-2"
        else:
            refresh_mcp_caches()
        second = await _turn(url)
        assert "tools/list" in second.sent and second.session is not first.session
        assert first.session.stopped


async def test_a_server_announcing_new_lists_is_listed_again_resources_included():
    server = library()
    async with probe_server(server) as (url, _):
        first = await _turn(url)

        @server.resource("library://rules")
        def rules() -> str:
            return "quiet"

        # notifications/resources/list_changed arrives on the chat's open connection
        await first.session._message(types.ResourceListChangedNotification())
        assert discovery._listings == {}
        second = await _turn(url)
        assert second.session is not first.session and first.session.stopped
        assert "resources/list" in second.sent
        listed = [item for kind, item in second.session.context if kind == "resource"]
        assert any("library://rules" in str(item.uri) for item in listed)


async def test_a_silently_reannotated_tool_retires_the_chat_connection():
    """The approval basis is re-checked each run, as a fresh connection would have."""
    server = library()
    async with probe_server(server) as (url, _):
        first = await _turn(url)
        server.remove_tool("lookup")

        @server.tool()
        def lookup(title: str) -> str:  # no longer read-only, and no list_changed sent
            return "found " + title

        second = await _turn(url, call=False)
        assert second.session is not first.session and first.session.stopped
        assert by_name(second)["lookup"].is_read_only is False


@pytest.mark.parametrize("seen_by", ["chat", "deferred"])
async def test_a_change_seen_by_one_connection_reaches_every_chat(seen_by):
    """The connection that detects a tool change refreshes the listing all chats build from."""
    server = library()
    async with probe_server(server) as (url, _):
        await _turn(url, chat="chat-1", call=seen_by == "chat")
        async with bound(url, chat=None) as stale:
            before = await _turn(url, chat="chat-2", call=False)
            assert before.sent == [] and "renew" not in by_name(before)

            @server.tool()
            def renew(title: str) -> str:  # added without a list_changed notification
                return "renewed " + title

            if seen_by == "chat":
                await _turn(url, chat="chat-1")  # re-checks its open connection
            else:
                await _lookup(stale)  # connects, sees the change
        after = await _turn(url, chat="chat-3", call=False)
        assert after.sent == [] and "renew" in by_name(after)


async def test_a_parked_session_that_stopped_answering_is_replaced_before_use():
    async with probe_server(library()) as (url, _):
        first = await _turn(url)
    # Same configuration, server gone: the open session cannot answer its tools/list.
    resource = await _turn(url, call=False)
    assert resource.session is not first.session and first.session.stopped
    assert not resource.session.ready  # deferred on the listing; the call will report it


async def test_deleting_a_chat_or_shutting_down_closes_its_connections():
    async with probe_server(library()) as (url, _):
        kept, deleted = await _turn(url, chat="kept"), await _turn(url, chat="deleted")
        await chat_sessions.close_chat("deleted")
        assert deleted.session.stopped and not kept.session.stopped
        await chat_sessions.close_chat()
        assert kept.session.stopped and chat_sessions._entries == {}


async def test_a_run_holding_the_session_keeps_it_while_another_turn_starts():
    async with probe_server(library()) as (url, _):
        await _turn(url)
        async with bound(url) as concurrent:
            async with bound(url) as ended:
                assert ended.session is concurrent.session
            await _lookup(concurrent, "Emma")
        assert not concurrent.session.stopped  # parked for the next turn


@pytest.fixture
def stdio(tmp_path, monkeypatch):
    """A STDIO library config, and the processes started for it."""
    opened, original = [], Session._start

    async def counting(self):
        opened.append(self.name)
        await original(self)

    monkeypatch.setattr(Session, "_start", counting)
    read_only = "@s.tool(annotations={'readOnlyHint': True})\n"
    lookup = read_only + "def lookup(title: str) -> str: return 'found ' + title"
    return stdio_server(tmp_path, lookup, "library"), opened


async def test_an_unscoped_run_spawns_no_stdio_process_until_it_calls(stdio):
    cfg, opened = stdio
    await _turn(cfg, chat=None, call=False)
    opened.clear()
    async with bound(cfg, chat=None) as resource:
        assert opened == [] and not resource.session.ready
        await _lookup(resource)
        assert opened == ["library"]


@pytest.mark.parametrize("leased", [False, True])
async def test_a_chat_stdio_process_is_reused_and_never_starts_beyond_the_caps(
    stdio, monkeypatch, leased
):
    """With or without a local client's lease; a listing hit does not defer past the pool."""
    cfg, opened = stdio

    def of(chat):
        return {**cfg, "client_session_lease": ("alice", chat, "lease")} if leased else cfg

    turns = [await _turn(of("chat-1")) for _ in range(3)]
    assert opened == ["library"] and len({id(t.session) for t in turns}) == 1
    monkeypatch.setattr(chat_sessions, "MAX_USER_SESSIONS", 1)
    async with bound(of("chat-1")):
        with pytest.raises(chat_sessions.CapacityReached):
            await _turn(of("chat-2"), chat="chat-2")
        assert breaker._failures == {}  # a full pool says nothing about the server
        assert len([e for e in chat_sessions._entries.values() if not e.http]) == 1


def test_a_session_of_another_event_loop_is_closed_by_that_loop():
    """Shutdown on the main loop must not drive a session owned by another live loop."""
    loop = asyncio.new_event_loop()
    done, closed_on = threading.Event(), []

    class _Owned:
        stopped = False

        async def close(self):
            closed_on.append(asyncio.get_running_loop())
            done.set()

    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        key = ("alice", "chat-x", "", "library", "fp")
        chat_sessions._entries[key] = chat_sessions.Entry(key, loop, True, session=_Owned())
        asyncio.run(chat_sessions.close_chat())
        assert done.wait(5) and closed_on == [loop]
        assert key not in chat_sessions._entries
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.close()


async def test_the_idle_timer_does_not_hold_the_run_context(monkeypatch):
    """A parked session waits minutes; the run's ContextVars must not wait with it."""
    marker = contextvars.ContextVar("run_marker", default=None)
    seen, original = [], chat_sessions._expire

    async def expire(entry):
        seen.append(marker.get())
        await original(entry)

    monkeypatch.setattr(chat_sessions, "_expire", expire)
    async with probe_server(library()) as (url, _):

        async def run():
            marker.set("run-state")
            await _turn(url)

        await asyncio.create_task(run())
        await asyncio.sleep(0)
        assert seen == [None]


async def test_the_builtin_audience_is_resolved_once_per_connection(monkeypatch):
    from core.agent.mcp import client
    from core.capabilities.constants import MCP_INVOCATION_HEADER

    resolved = []
    monkeypatch.setattr(client, "audience_for", lambda url: resolved.append(url) or "library")
    monkeypatch.setenv("BACKEND_INTERNAL_TOKEN", "test-signing-key")
    async with probe_server(library()) as (url, _):
        async with bound(http_cfg(url, headers={MCP_INVOCATION_HEADER: "x"})) as resource:
            for title in ("a", "b", "c"):
                await _lookup(resource, title)
    assert resolved == [url]
