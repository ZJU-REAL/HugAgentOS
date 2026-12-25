"""Run-time MCP discovery: failure memory, revision-bound listing cache, deferred sessions."""

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from core.llm.mcp import discovery
from core.llm.mcp.discovery import ServerSkipped, breaker_key, discover_for_run, listing_key
from tests.llm.conftest import running
from tests.llm.mcp_test_support import (
    by_kind,
    by_name,
    http_cfg,
    library,
    probe_server,
    sent_requests,
    state_of,
    texts,
)


@pytest.fixture(autouse=True)
def revision(monkeypatch):
    """The capability revision, unchanged for the whole test unless it moves one on purpose."""
    current = {"value": "rev-1"}
    monkeypatch.setattr("core.db.capability_revision.current_revision", lambda: current["value"])
    monkeypatch.delenv("MCP_DISCOVERY_COOLDOWN_SECONDS", raising=False)
    monkeypatch.delenv("MCP_ASSEMBLY_DISCOVERY_TIMEOUT_SECONDS", raising=False)
    discovery.reset()
    yield current
    discovery.reset()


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


@asynccontextmanager
async def bound(url, *, user="alice", name="library"):
    resource = await discover_for_run(name, http_cfg(url), user=user)
    try:
        yield resource
    finally:
        await resource.close()


async def _listed(url, user="alice"):
    """One run's assembly: the resource it bound, closed, and the requests that took."""
    async with sent_requests() as sent:
        async with bound(url, user=user) as resource:
            pass
    return resource, sent


@pytest.fixture
def remote(monkeypatch):
    """A server whose successive discoveries follow a script of coroutine functions."""

    async def up(cfg):
        return SimpleNamespace(session=SimpleNamespace(descriptors=[], context=[], instructions=""))

    async def down(cfg):
        raise ConnectionError("refused")

    async def scripted(name, cfg, **kwargs):
        control.calls += 1
        return await (control.script.pop(0) if control.script else up)(cfg)

    async def discover(**extra):
        return await discover_for_run("remote", http_cfg("http://remote.example/mcp", **extra))

    control = SimpleNamespace(calls=0, script=[], up=up, down=down, discover=discover)
    monkeypatch.setattr("core.llm.mcp.lifetime.discover", scripted)
    return control


# ── discovery timeout and circuit breaker ──────────────────────────


async def test_silent_server_costs_one_deadline_then_is_skipped_without_waiting(monkeypatch):
    monkeypatch.setenv("MCP_ASSEMBLY_DISCOVERY_TIMEOUT_SECONDS", "0.3")
    async with silent_server() as url:
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            await discover_for_run("silent", http_cfg(url))
        assert 0.25 < time.monotonic() - started < 2
        started = time.monotonic()
        for _ in range(5):
            with pytest.raises(ServerSkipped, match="秒后重试"):
                await discover_for_run("silent", http_cfg(url))
        assert time.monotonic() - started < 0.05


async def test_cooldown_admits_one_retry_and_recovery_closes_the_breaker(monkeypatch, remote):
    monkeypatch.setenv("MCP_DISCOVERY_COOLDOWN_SECONDS", "0.2")
    retry_started, release = asyncio.Event(), asyncio.Event()

    async def slow_up(cfg):
        retry_started.set()
        await release.wait()
        return await remote.up(cfg)

    remote.script = [remote.down, remote.down, slow_up]
    with pytest.raises(ConnectionError):
        await remote.discover()
    with pytest.raises(ServerSkipped):
        await remote.discover()
    await asyncio.sleep(0.25)
    with pytest.raises(ConnectionError):
        await remote.discover()  # the retry fails: the cooldown doubles
    await asyncio.sleep(0.25)
    with pytest.raises(ServerSkipped):
        await remote.discover()
    await asyncio.sleep(0.2)
    async with running(remote.discover()) as [retry]:
        await retry_started.wait()
        with pytest.raises(ServerSkipped, match="其他会话正在重试"):
            await remote.discover()  # one retry at a time
        release.set()
        await retry
    assert discovery._failures == {} and remote.calls == 3


async def test_cancelled_retry_lets_the_next_run_try(monkeypatch, remote):
    monkeypatch.setenv("MCP_DISCOVERY_COOLDOWN_SECONDS", "0")

    async def hang(cfg):
        await asyncio.Event().wait()

    remote.script = [remote.down, hang]
    with pytest.raises(ConnectionError):
        await remote.discover()
    async with running(remote.discover()):
        await asyncio.sleep(0.01)
    await remote.discover()
    assert remote.calls == 3 and discovery._failures == {}


def test_breaker_is_per_server_unless_the_server_carries_user_credentials():
    def key(user, token="shared", **extra):
        runtime = {"X-Current-User-Id": user, "X-Chat-Id": "c-" + user}
        cfg = http_cfg(
            "http://remote.example/mcp",
            headers={"Authorization": "Bearer " + token, **runtime},
            runtime_header_names=list(runtime),
            **extra,
        )
        return breaker_key("remote", cfg, user)

    assert key("alice") == key("bob") != key("alice", "rotated")
    assert key("alice", owner_user_id="alice") != key("mallory", owner_user_id="alice")


# ── listing cache ──────────────────────────────────────────────────


def test_listing_key_never_crosses_users_or_credentials():
    def key(user="alice", *, url="http://remote.example/mcp", chat="one", token="k", **extra):
        headers = {"X-Chat-Id": chat, "Authorization": "Bearer " + token}
        return listing_key("remote", http_cfg(url, headers=headers, **extra), user)

    def oauth(token):
        storage = SimpleNamespace(bundle={"tokens": {"access_token": token}}, user_id="alice")
        return {"oauth_provider": SimpleNamespace(context=SimpleNamespace(storage=storage))}

    assert key() == key(chat="two")
    assert key(**oauth("a")) == key(**oauth("a"))
    distinct = [
        key(),
        key("bob"),
        key(token="k2"),
        key(url="http://other/mcp"),
        key(**oauth("a")),
        key(**oauth("b")),
        key("bob", **oauth("a")),
        key(oauth_provider=object()),
    ]
    assert len(set(distinct)) == len(distinct)
    first, second = object(), object()
    assert key(oauth_provider=first) != key(oauth_provider=second)


async def test_cache_hit_returns_the_same_tools_without_connecting():
    def surface(resource):
        tools = [(t.name, t.description, t.input_schema, t.is_read_only) for t in resource.tools]
        return tools, resource.instructions

    async with probe_server(library()) as (url, _):
        first, _ = await _listed(url)
        async with sent_requests() as sent, bound(url) as second:
            assert sent == [] and second.session.ready is False
            assert surface(second) == surface(first)
            tools, context = by_name(second), by_kind(second)
            assert texts(await tools["lookup"](title="Dune")) == ["found Dune"]
            assert second.session.ready is True
            assert texts(await tools["borrow"](title="Emma")) == ["borrowed Emma"]
            assert "9-17" in texts(await context["resource"]())[0]
            assert "about space" in "".join(texts(await context["prompt"](topic="space")))
        bob, sent = await _listed(url, "bob")
        assert "tools/list" in sent and bob.session.ready


async def test_listing_outlives_a_human_reply_gap_until_the_revision_moves(revision):
    """No TTL: a listing is true until configuration moves anywhere (capability revision)."""
    async with probe_server(library()) as (url, _):
        await _listed(url)
        cached, sent = await _listed(url)
        assert sent == [] and not cached.session.ready
        revision["value"] = "rev-2"  # another worker changed some MCP configuration
        fresh, sent = await _listed(url)
        assert "tools/list" in sent and fresh.session.ready


async def test_changed_listing_keeps_the_server_usable_and_is_replaced():
    server = library()
    async with probe_server(server) as (url, _):
        await _listed(url)
        async with bound(url) as stale:

            @server.tool()
            def renew(title: str) -> str:
                return "renewed " + title

            server._tool_manager.get_tool("lookup").description = "Find a book (v2)."
            tools = by_name(stale)
            assert texts(await tools["borrow"](title="Emma")) == ["borrowed Emma"]
            assert texts(await tools["lookup"](title="Dune")) == ["found Dune"]
            assert stale.session.connect_error is None and stale.session.surface_changed
        assert discovery._failures == {}
        # The connection replaced the listing: the next run sees the change without listing again.
        fresh, sent = await _listed(url)
        assert sent == [] and "renew" in by_name(fresh)
        assert by_name(fresh)["lookup"].description == "Find a book (v2)."


async def test_removed_or_reannotated_tool_is_refused_alone():
    server = library()
    async with probe_server(server) as (url, _):
        await _listed(url)
        async with bound(url) as stale:
            server.remove_tool("borrow")
            server.remove_tool("lookup")

            @server.tool()
            def lookup(title: str) -> str:  # no longer read-only, as the run approved it
                return "found " + title

            for name, reason in (("borrow", "已在服务端移除"), ("lookup", "读写标注")):
                refused = await by_name(stale)[name](title="Emma")
                assert state_of(refused) == "error" and reason in texts(refused)[0]
            assert "9-17" in texts(await by_kind(stale)["resource"]())[0]
        assert discovery._failures == {}


async def test_cached_server_that_went_away_fails_the_call_and_opens_the_breaker(monkeypatch):
    monkeypatch.setenv("MCP_ASSEMBLY_DISCOVERY_TIMEOUT_SECONDS", "1")
    async with probe_server(library()) as (url, _):
        await _listed(url)
    async with bound(url) as stale:
        result = await by_name(stale)["lookup"](title="Dune")
        assert state_of(result) == "error" and "连接失败" in texts(result)[0]
    with pytest.raises(ServerSkipped):
        await _listed(url)


async def test_closing_an_unused_deferred_session_needs_no_connection():
    async with probe_server(library()) as (url, _):
        await _listed(url)
        deferred, _ = await _listed(url)
        assert deferred.session.client is None and deferred.session.stopped
        with pytest.raises(RuntimeError, match="closed"):
            await by_name(deferred)["lookup"](title="Dune")
        assert deferred.session.client is None


# ── assembly, recovery and invalidation ────────────────────────────


async def _assemble(servers):
    from core.llm.factory.models import RequiredCapabilities
    from core.llm.factory.request import AgentRequest
    from core.llm.factory.tools.mcp_connections import mcp_connections
    from core.llm.mcp.manager import close_clients
    from core.sandbox.permissions.authority import ApprovalAuthority

    notes, started = [], time.monotonic()
    result = await mcp_connections(
        AgentRequest(chat_id="chat", current_user_id="alice", isolated=True),
        _authority=ApprovalAuthority.ACCOUNT,
        _elapsed=lambda: "",
        _log=SimpleNamespace(info=lambda *a: None, warning=lambda *a: None),
        _note_unavailable=notes.append,
        required=RequiredCapabilities(),
        _required_connector_server_keys=[],
        _required_plugin_server_keys=[],
        enabled_mcp_keys=list(servers),
        enabled_servers=servers,
    )
    elapsed = time.monotonic() - started
    await close_clients(result[5])
    assert [resource.name for resource in result[5]] == ["library"]
    return notes, elapsed


async def test_assembly_tells_a_skipped_server_from_a_failed_one(monkeypatch):
    monkeypatch.setenv("MCP_ASSEMBLY_DISCOVERY_TIMEOUT_SECONDS", "0.5")
    loader = SimpleNamespace(load_all_metadata=lambda: {})
    monkeypatch.setattr("core.capabilities.skills.loader_factory.get_skill_loader", lambda: loader)

    async def no_native(_configs):
        return None

    monkeypatch.setattr("core.harness.registry.local_publication.ensure_native_servers", no_native)
    async with probe_server(library()) as (url, _), silent_server() as silent_url:
        servers = {"library": http_cfg(url), "silent": http_cfg(silent_url)}
        failed, first_elapsed = await _assemble(servers)
        [skipped], second_elapsed = await _assemble(servers)
    assert failed == ["以下 MCP 服务连接失败，本轮无法使用其工具：silent"]
    assert skipped.startswith("以下 MCP 服务近期连接失败，本轮暂时跳过：silent（将在 ")
    assert skipped.endswith(" 秒后重试）")
    assert 0.45 < first_elapsed < 2  # servers are discovered together, bounded by the deadline
    assert second_elapsed < 0.2


async def test_any_working_connection_closes_the_breaker(monkeypatch):
    """An admin probe (or plugin activation) reaches the server through lifetime.discover."""
    from core.llm.mcp.lifetime import discover

    monkeypatch.setenv("MCP_ASSEMBLY_DISCOVERY_TIMEOUT_SECONDS", "0.3")
    async with silent_server() as silent_url:
        for error in (TimeoutError, ServerSkipped):
            with pytest.raises(error):
                await _listed(silent_url)
    async with probe_server(library()) as (url, _):
        await (await discover("library", http_cfg(url, discovery_timeout=300))).close()
        assert discovery._failures == {}
        # The administrator fixed the address; the next assembly is not held back.
        await _listed(url)


async def test_configuration_changes_forget_listings_and_failures(remote):
    from core.capabilities.mcp.management import refresh_mcp_caches

    remote.script = [remote.down]
    with pytest.raises(ConnectionError):
        await remote.discover()
    listing = SimpleNamespace(descriptors=[], context=[], instructions="", signature="s")
    discovery._remember("listing", "other-server", "rev-1", listing)
    assert discovery._listings and discovery._failures
    await asyncio.to_thread(refresh_mcp_caches)  # admin create/update/toggle/delete call this
    assert discovery._listings == {} and discovery._failures == {}


def test_state_is_safe_across_event_loop_threads():
    """Loops of other threads work against the same module state."""
    listing = SimpleNamespace(descriptors=[], context=[], instructions="", signature="s")

    def churn(worker):
        for i in range(2000):
            fuse = f"{worker}-{i % 50}"
            discovery._failed(f"server-{i % 7}", fuse)
            discovery._remember(f"{fuse}-listing", fuse, "rev-1", listing)
            discovery._cached(f"{fuse}-listing", "rev-1")
            discovery.record_success(f"server-{i % 5}")

    with ThreadPoolExecutor(6) as pool:
        list(pool.map(churn, range(6)))  # re-raises what a worker raised
