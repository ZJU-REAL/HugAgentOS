"""Run-time HTTP MCP discovery: failure memory, short listing cache and deferred sessions."""
import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from agentscope.message import TextBlock
from mcp.server.mcpserver import MCPServer

from core.llm.mcp import discovery
from core.llm.mcp.client import discovery_timeout
from core.llm.mcp.discovery import ServerSkipped, breaker_key, discover_for_run, listing_key
from tests.llm.test_mcp_parallel_execution import probe_server


@pytest.fixture(autouse=True)
def _fresh_policy(monkeypatch):
    discovery.reset()
    monkeypatch.delenv("MCP_DISCOVERY_COOLDOWN_SECONDS", raising=False)
    monkeypatch.delenv("MCP_LISTING_CACHE_TTL_SECONDS", raising=False)
    monkeypatch.delenv("MCP_ASSEMBLY_DISCOVERY_TIMEOUT_SECONDS", raising=False)
    yield
    discovery.reset()


def _state(chunk):
    return str(getattr(chunk.state, "value", chunk.state))


def _texts(chunk):
    return [block.text for block in chunk.content if isinstance(block, TextBlock)]


@asynccontextmanager
async def silent_server():
    """Accepts connections and never answers: the case that used to cost a full timeout."""
    held = []

    async def hold(reader, writer):
        held.append(writer)
        await asyncio.Event().wait()

    server = await asyncio.start_server(hold, "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/mcp"
    finally:
        for writer in held:
            writer.close()
        server.close()


def _library(instructions="Use lookup for catalogue questions."):
    server = MCPServer("library", instructions=instructions)

    @server.tool(annotations={"readOnlyHint": True})
    def lookup(title: str) -> str:
        """Find a book."""
        return "found " + title

    @server.tool()
    def borrow(title: str) -> str:
        return "borrowed " + title

    @server.resource("library://hours")
    def hours() -> str:
        return "9-17"

    @server.prompt()
    def recommend(topic: str) -> str:
        return "Recommend a book about " + topic

    return server


async def _sent(action):
    """Count MCP requests a block sends through the SDK."""
    from mcp.client.session import ClientSession
    sent, original = [], ClientSession.send_request

    async def counting(self, request, *args, **kwargs):
        sent.append(getattr(request, "method", type(request).__name__))
        return await original(self, request, *args, **kwargs)

    ClientSession.send_request = counting
    try:
        result = await action()
    finally:
        ClientSession.send_request = original
    return result, sent


def _surface(resource):
    return [(t.name, t.description, t.input_schema, t.is_read_only) for t in resource.tools], resource.instructions


def _cfg(url, **extra):
    return {"transport": "streamable_http", "url": url, **extra}


# ── discovery timeout ──────────────────────────────────────────────


def test_discovery_keeps_the_30s_default_outside_assembly(monkeypatch):
    monkeypatch.setenv("MCP_ASSEMBLY_DISCOVERY_TIMEOUT_SECONDS", "4")
    # Probes, plugin activation and the STDIO pool read the config directly.
    assert discovery_timeout({"transport": "streamable_http"}) == 30.0
    assert discovery_timeout({"transport": "stdio"}) == 30.0
    assert discovery_timeout({"transport": "sse", "discovery_timeout": 300}) == 300.0


@pytest.mark.asyncio
async def test_only_assembly_takes_the_configured_shorter_deadline(monkeypatch):
    seen = []

    async def fake_discover(name, cfg, **kwargs):
        seen.append(discovery_timeout(cfg))
        return SimpleNamespace(session=SimpleNamespace(descriptors=[], context=[], instructions=""))

    monkeypatch.setattr("core.llm.mcp.lifetime.discover", fake_discover)
    await discover_for_run("a", _cfg("http://a.example/mcp"))
    monkeypatch.setenv("MCP_ASSEMBLY_DISCOVERY_TIMEOUT_SECONDS", "4")
    await discover_for_run("b", _cfg("http://b.example/mcp"))
    await discover_for_run("c", _cfg("http://c.example/mcp", discovery_timeout=60))
    monkeypatch.setenv("MCP_ASSEMBLY_DISCOVERY_TIMEOUT_SECONDS", "nonsense")
    await discover_for_run("d", _cfg("http://d.example/mcp"))
    assert seen == [30.0, 4.0, 60.0, 30.0]


@pytest.mark.asyncio
async def test_silent_server_times_out_at_the_discovery_deadline(monkeypatch):
    monkeypatch.setenv("MCP_ASSEMBLY_DISCOVERY_TIMEOUT_SECONDS", "0.3")
    async with silent_server() as url:
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            await discover_for_run("silent", _cfg(url))
        assert 0.25 < time.monotonic() - started < 2


# ── circuit breaker ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_failed_server_is_skipped_without_waiting_during_cooldown(monkeypatch):
    monkeypatch.setenv("MCP_ASSEMBLY_DISCOVERY_TIMEOUT_SECONDS", "0.3")
    async with silent_server() as url:
        with pytest.raises(TimeoutError):
            await discover_for_run("silent", _cfg(url))
        started = time.monotonic()
        for _ in range(5):
            with pytest.raises(ServerSkipped, match="秒后重试"):
                await discover_for_run("silent", _cfg(url))
        assert time.monotonic() - started < 0.05


@pytest.mark.asyncio
async def test_cooldown_admits_one_retry_and_recovery_closes_the_breaker(monkeypatch):
    monkeypatch.setenv("MCP_DISCOVERY_COOLDOWN_SECONDS", "0.2")
    outcomes = ["down", "down", "up"]
    calls = []
    retry_started, release = asyncio.Event(), asyncio.Event()

    async def fake_discover(name, cfg, **kwargs):
        calls.append(name)
        outcome = outcomes.pop(0)
        if len(calls) == 3:
            retry_started.set()
            await release.wait()
        if outcome == "down":
            raise ConnectionError("refused")
        return SimpleNamespace(session=SimpleNamespace(descriptors=[], context=[], instructions=""))

    monkeypatch.setattr("core.llm.mcp.lifetime.discover", fake_discover)
    cfg = _cfg("http://remote.example/mcp")
    with pytest.raises(ConnectionError):
        await discover_for_run("remote", cfg)
    with pytest.raises(ServerSkipped):
        await discover_for_run("remote", cfg)
    await asyncio.sleep(0.25)
    with pytest.raises(ConnectionError):
        await discover_for_run("remote", cfg)  # the retry fails: the cooldown doubles
    await asyncio.sleep(0.25)
    with pytest.raises(ServerSkipped):
        await discover_for_run("remote", cfg)
    await asyncio.sleep(0.2)

    retry = asyncio.create_task(discover_for_run("remote", cfg))
    await retry_started.wait()
    with pytest.raises(ServerSkipped, match="其他会话正在重试"):
        await discover_for_run("remote", cfg)  # one retry at a time
    release.set()
    await retry
    assert discovery._failures == {}
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_cancelled_retry_lets_the_next_run_try(monkeypatch):
    monkeypatch.setenv("MCP_DISCOVERY_COOLDOWN_SECONDS", "0")
    calls = []

    async def fake_discover(name, cfg, **kwargs):
        calls.append(name)
        if len(calls) == 1:
            raise ConnectionError("refused")
        if len(calls) == 2:
            await asyncio.Event().wait()
        return SimpleNamespace(session=SimpleNamespace(descriptors=[], context=[], instructions=""))

    monkeypatch.setattr("core.llm.mcp.lifetime.discover", fake_discover)
    cfg = _cfg("http://remote.example/mcp")
    with pytest.raises(ConnectionError):
        await discover_for_run("remote", cfg)
    retry = asyncio.create_task(discover_for_run("remote", cfg))
    await asyncio.sleep(0.01)
    retry.cancel()
    with pytest.raises(asyncio.CancelledError):
        await retry
    await discover_for_run("remote", cfg)
    assert len(calls) == 3 and discovery._failures == {}


def test_breaker_is_per_server_unless_the_server_carries_user_credentials():
    def run_cfg(user, **extra):
        return _cfg("http://remote.example/mcp", headers={"Authorization": "Bearer shared", "X-Current-User-Id": user,
                                                           "X-Chat-Id": "c-" + user},
                    runtime_header_names=["X-Chat-Id", "X-Current-User-Id"], **extra)

    assert breaker_key("remote", run_cfg("alice"), "alice") == breaker_key("remote", run_cfg("bob"), "bob")
    private = {"owner_user_id": "alice"}
    assert (breaker_key("remote", run_cfg("alice", **private), "alice")
            != breaker_key("remote", run_cfg("alice", **private), "mallory"))
    rotated = run_cfg("alice")
    rotated["headers"]["Authorization"] = "Bearer rotated"
    assert breaker_key("remote", rotated, "alice") != breaker_key("remote", run_cfg("alice"), "alice")


# ── listing cache ──────────────────────────────────────────────────


def _oauth(token, user=None):
    storage = SimpleNamespace(bundle={"tokens": {"access_token": token}}, user_id=user)
    return SimpleNamespace(context=SimpleNamespace(storage=storage))


def test_listing_key_never_crosses_users_or_credentials():
    cfg = _cfg("http://remote.example/mcp", headers={"X-Chat-Id": "one", "Authorization": "Bearer k"})
    other_chat = {**cfg, "headers": {"X-Chat-Id": "two", "Authorization": "Bearer k"}}
    assert listing_key("remote", cfg, "alice") == listing_key("remote", other_chat, "alice")
    assert listing_key("remote", cfg, "alice") != listing_key("remote", cfg, "bob")
    rotated = {**cfg, "headers": {"X-Chat-Id": "one", "Authorization": "Bearer k2"}}
    assert listing_key("remote", cfg, "alice") != listing_key("remote", rotated, "alice")
    assert listing_key("remote", cfg, "alice") != listing_key("remote", {**cfg, "url": "http://other/mcp"}, "alice")

    alice = {**cfg, "oauth_provider": _oauth("token-a", "alice")}
    assert listing_key("remote", alice, "alice") == listing_key(
        "remote", {**cfg, "oauth_provider": _oauth("token-a", "alice")}, "alice")
    assert listing_key("remote", alice, "alice") != listing_key(
        "remote", {**cfg, "oauth_provider": _oauth("token-b", "alice")}, "alice")
    assert listing_key("remote", alice, "alice") != listing_key("remote", alice, "bob")
    opaque = {**cfg, "oauth_provider": object()}
    assert listing_key("remote", opaque, "alice") != listing_key(
        "remote", {**cfg, "oauth_provider": object()}, "alice")


@pytest.mark.asyncio
async def test_cache_hit_returns_the_same_tools_without_connecting():
    async with probe_server(_library()) as (url, _):
        cfg = _cfg(url, headers={"X-Current-User-Id": "alice"})
        first = await discover_for_run("library", cfg, user="alice")
        live = _surface(first)
        await first.close()

        second, sent = await _sent(lambda: discover_for_run("library", cfg, user="alice"))
        try:
            assert sent == []
            assert second.session.ready is False
            assert _surface(second) == live
            assert sorted(t.name for t in second.tools) == sorted(t.name for t in first.tools)
            tools = {t.name: t for t in second.tools}
            assert _texts(await tools["lookup"](title="Dune")) == ["found Dune"]
            assert second.session.ready is True
            assert _texts(await tools["borrow"](title="Emma")) == ["borrowed Emma"]
            context = {t.kind: t for t in second.tools if hasattr(t, "kind")}
            assert "9-17" in _texts(await context["resource"]())[0]
            assert "about space" in "".join(_texts(await context["prompt"](topic="space")))
        finally:
            await second.close()


@pytest.mark.asyncio
async def test_cached_listing_is_per_user():
    async with probe_server(_library()) as (url, _):
        alice = await discover_for_run("library", _cfg(url, headers={"X-Current-User-Id": "alice"}), user="alice")
        await alice.close()
        bob, sent = await _sent(lambda: discover_for_run(
            "library", _cfg(url, headers={"X-Current-User-Id": "bob"}), user="bob"))
        await bob.close()
        assert "tools/list" in sent and bob.session.ready


@pytest.mark.asyncio
async def test_listing_expires_and_ttl_zero_disables_it(monkeypatch):
    monkeypatch.setenv("MCP_LISTING_CACHE_TTL_SECONDS", "0.2")
    async with probe_server(_library()) as (url, _):
        await (await discover_for_run("library", _cfg(url), user="alice")).close()
        cached = await discover_for_run("library", _cfg(url), user="alice")
        assert not cached.session.ready
        await asyncio.sleep(0.25)
        fresh, sent = await _sent(lambda: discover_for_run("library", _cfg(url), user="alice"))
        await fresh.close()
        assert "tools/list" in sent

        monkeypatch.setenv("MCP_LISTING_CACHE_TTL_SECONDS", "0")
        discovery.reset()
        await (await discover_for_run("library", _cfg(url), user="alice")).close()
        again = await discover_for_run("library", _cfg(url), user="alice")
        assert again.session.ready
        await again.close()


@pytest.mark.asyncio
async def test_first_party_servers_keep_listings_longer(monkeypatch):
    monkeypatch.setenv("MCP_LISTING_CACHE_TTL_SECONDS", "0")
    monkeypatch.setattr(discovery, "audience_for", lambda url: "library")
    async with probe_server(_library()) as (url, _):
        await (await discover_for_run("library", _cfg(url), user="alice")).close()
        cached = await discover_for_run("library", _cfg(url), user="alice")
        assert not cached.session.ready
        assert next(iter(discovery._listings.values())).expires - time.monotonic() > 50


async def _stale_run(server, url):
    """A run built on a cached listing, before the server's tools change."""
    await (await discover_for_run("library", _cfg(url), user="alice")).close()
    stale = await discover_for_run("library", _cfg(url), user="alice")
    assert not stale.session.ready
    return stale, {t.name: t for t in stale.tools}


@pytest.mark.asyncio
async def test_changed_listing_keeps_the_server_usable_and_is_dropped():
    server = _library()
    async with probe_server(server) as (url, _):
        stale, tools = await _stale_run(server, url)

        @server.tool()
        def renew(title: str) -> str:
            return "renewed " + title

        server._tool_manager.get_tool("lookup").description = "Find a book (catalogue v2)."
        try:
            assert _texts(await tools["borrow"](title="Emma")) == ["borrowed Emma"]
            assert _texts(await tools["lookup"](title="Dune")) == ["found Dune"]
            assert stale.session.connect_error is None
        finally:
            await stale.close()
        assert discovery._failures == {} and discovery._listings == {}
        # The next run lists the server afresh and sees the change.
        fresh = await discover_for_run("library", _cfg(url), user="alice")
        try:
            assert fresh.session.ready and "renew" in {t.name for t in fresh.tools}
            assert {t.name: t for t in fresh.tools}["lookup"].description == "Find a book (catalogue v2)."
        finally:
            await fresh.close()


@pytest.mark.asyncio
async def test_removed_or_reannotated_tool_is_refused_alone():
    server = _library()
    async with probe_server(server) as (url, _):
        stale, tools = await _stale_run(server, url)
        server.remove_tool("borrow")
        server.remove_tool("lookup")

        @server.tool()
        def lookup(title: str) -> str:  # no longer read-only: the run approved it as read-only
            return "found " + title

        try:
            removed = await tools["borrow"](title="Emma")
            assert _state(removed) == "error" and "已在服务端移除" in _texts(removed)[0]
            reannotated = await tools["lookup"](title="Dune")
            assert _state(reannotated) == "error" and "读写标注" in _texts(reannotated)[0]
            context = {t.kind: t for t in stale.tools if hasattr(t, "kind")}
            assert "9-17" in _texts(await context["resource"]())[0]
        finally:
            await stale.close()
        assert discovery._failures == {}


@pytest.mark.asyncio
async def test_cached_server_that_went_away_fails_the_call_and_opens_the_breaker(monkeypatch):
    monkeypatch.setenv("MCP_ASSEMBLY_DISCOVERY_TIMEOUT_SECONDS", "1")
    async with probe_server(_library()) as (url, _):
        await (await discover_for_run("library", _cfg(url), user="alice")).close()
        stale = await discover_for_run("library", _cfg(url), user="alice")
    try:
        result = await {t.name: t for t in stale.tools}["lookup"](title="Dune")
        assert _state(result) == "error" and "连接失败" in _texts(result)[0]
    finally:
        await stale.close()
    with pytest.raises(ServerSkipped):
        await discover_for_run("library", _cfg(url), user="alice")


@pytest.mark.asyncio
async def test_closing_an_unused_deferred_session_needs_no_connection():
    async with probe_server(_library()) as (url, _):
        await (await discover_for_run("library", _cfg(url), user="alice")).close()
        deferred = await discover_for_run("library", _cfg(url), user="alice")
        await deferred.close()
        assert deferred.session.client is None and deferred.session.stopped
        with pytest.raises(RuntimeError, match="closed"):
            await {t.name: t for t in deferred.tools}["lookup"](title="Dune")
        assert deferred.session.client is None


# ── assembly ───────────────────────────────────────────────────────


async def _assemble(enabled_servers, notes):
    from core.llm.factory.models import RequiredCapabilities
    from core.llm.factory.request import AgentRequest
    from core.llm.factory.tools.mcp_connections import mcp_connections
    from core.llm.mcp.manager import close_clients
    from core.sandbox.permissions.authority import ApprovalAuthority

    request = AgentRequest(chat_id="chat", current_user_id="alice", isolated=True)
    started = time.monotonic()
    result = await mcp_connections(
        request, _authority=ApprovalAuthority.ACCOUNT, _elapsed=lambda: "",
        _log=SimpleNamespace(info=lambda *a: None, warning=lambda *a: None),
        _note_unavailable=notes.append, required=RequiredCapabilities(),
        _required_connector_server_keys=[], _required_plugin_server_keys=[],
        enabled_mcp_keys=list(enabled_servers), enabled_servers=enabled_servers)
    elapsed = time.monotonic() - started
    await close_clients(result[5])
    return [resource.name for resource in result[5]], elapsed


@pytest.mark.asyncio
async def test_assembly_tells_a_skipped_server_from_a_failed_one(monkeypatch):
    monkeypatch.setenv("MCP_ASSEMBLY_DISCOVERY_TIMEOUT_SECONDS", "0.5")
    loader = SimpleNamespace(load_all_metadata=lambda: {})
    monkeypatch.setattr("core.capabilities.skills.loader_factory.get_skill_loader", lambda: loader)

    async def no_native(_configs):
        return None

    monkeypatch.setattr("core.harness.registry.local_publication.ensure_native_servers", no_native)
    async with probe_server(_library()) as (url, _), silent_server() as silent_url:
        servers = {"library": _cfg(url), "silent": _cfg(silent_url)}
        first_notes, second_notes = [], []
        first, first_elapsed = await _assemble(servers, first_notes)
        second, second_elapsed = await _assemble(servers, second_notes)
    assert first == second == ["library"]
    assert first_notes == ["以下 MCP 服务连接失败，本轮无法使用其工具：silent"]
    assert len(second_notes) == 1
    assert second_notes[0].startswith("以下 MCP 服务近期连接失败，本轮暂时跳过：silent（将在 ")
    assert second_notes[0].endswith(" 秒后重试）")
    assert 0.45 < first_elapsed < 2  # servers are discovered together, bounded by the deadline
    assert second_elapsed < 0.2


# ── recovery and invalidation ──────────────────────────────────────


@pytest.mark.asyncio
async def test_any_working_connection_closes_the_breaker(monkeypatch):
    """An admin probe (or plugin activation) reaches the server through lifetime.discover."""
    from core.llm.mcp.lifetime import discover

    monkeypatch.setenv("MCP_ASSEMBLY_DISCOVERY_TIMEOUT_SECONDS", "0.3")
    async with silent_server() as silent_url:
        with pytest.raises(TimeoutError):
            await discover_for_run("library", _cfg(silent_url), user="alice")
    async with probe_server(_library()) as (url, _):
        with pytest.raises(ServerSkipped):
            await discover_for_run("library", _cfg(silent_url), user="alice")
        probe = await discover("library", _cfg(url, discovery_timeout=300))
        await probe.close()
        assert discovery._failures == {}
        # The administrator fixed the address; the next assembly is not held back.
        resource = await discover_for_run("library", _cfg(url), user="alice")
        await resource.close()


@pytest.mark.asyncio
async def test_configuration_changes_forget_listings_and_failures(monkeypatch):
    from core.capabilities.mcp.management import refresh_mcp_caches

    monkeypatch.setenv("MCP_DISCOVERY_COOLDOWN_SECONDS", "300")
    async with probe_server(_library()) as (url, _):
        await (await discover_for_run("library", _cfg(url), user="alice")).close()

    async def down(name, cfg, **kwargs):
        raise ConnectionError("refused")

    monkeypatch.setattr("core.llm.mcp.lifetime.discover", down)
    with pytest.raises(ConnectionError):
        await discover_for_run("remote", _cfg("http://remote.example/mcp"))
    assert discovery._listings and discovery._failures
    await asyncio.to_thread(refresh_mcp_caches)  # admin create/update/toggle/delete call this
    assert discovery._listings == {} and discovery._failures == {}


@pytest.mark.asyncio
async def test_expired_entries_are_dropped_on_access(monkeypatch):
    monkeypatch.setenv("MCP_LISTING_CACHE_TTL_SECONDS", "0.1")
    async with probe_server(_library()) as (url, _):
        await (await discover_for_run("library", _cfg(url), user="alice")).close()
        assert len(discovery._listings) == 1
        await asyncio.sleep(0.15)
        assert discovery._cached("another-key") is None
        assert discovery._listings == {}


def test_state_is_safe_across_event_loop_threads():
    """Sub-agent threads run their own loops against the same module state."""
    import threading

    listing = SimpleNamespace(descriptors=[], context=[], instructions="")
    errors = []

    def churn(worker):
        try:
            for i in range(2000):
                fuse = f"{worker}-{i % 50}"
                discovery._failed(f"server-{i % 7}", fuse)
                discovery._remember(f"{fuse}-listing", fuse, _cfg("http://remote.example/mcp"), listing)
                discovery._cached(f"{fuse}-listing")
                discovery.record_success(f"server-{i % 5}")
        except Exception as exc:  # noqa: BLE001 - the assertion reports it
            errors.append(exc)

    threads = [threading.Thread(target=churn, args=(n,)) for n in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
