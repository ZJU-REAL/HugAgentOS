"""Every cache derived from MCP server rows is cleared after a committed change."""

import logging
from types import SimpleNamespace

import pytest
from core.agent.mcp import breaker
from core.capabilities.catalog import loader, public_catalog, resolver
from core.capabilities.mcp.cache_refresh import refresh_mcp_caches
from core.capabilities.mcp.configured_servers import McpServerConfigService
from core.foundation.harness.constants import MCP_CHANGED
from core.foundation.harness.registry.cache_invalidation import cache_invalidators
from prompts import prompt_runtime

OWNERS = {
    "mcp_server_configs",
    "catalog",
    "runtime_catalog",
    "capability_resolution",
    "prompt_cache",
    "mcp_discovery",
}


@pytest.fixture
def filled(monkeypatch):
    """One entry in each cache, and a prompt pool that needs no database."""
    monkeypatch.setattr(prompt_runtime, "_fetch_db_prompt_parts", lambda: {})
    monkeypatch.setattr(prompt_runtime, "_get_db_prompt_version", lambda: "v")
    service = McpServerConfigService.get_instance()
    monkeypatch.setattr(service, "_cache", {"stale": {}})
    loader._catalog_cache[True] = ("stale", {})
    public_catalog._overlay_cache[True] = ("stale",)
    resolver._capability_cache["stale"] = ("stale",)
    prompt_runtime._prompt_cache["stale"] = "stale"
    breaker._failures["stale"] = SimpleNamespace()
    contents = lambda: (
        service._cache,
        loader._catalog_cache,
        public_catalog._overlay_cache,
        resolver._capability_cache,
        prompt_runtime._prompt_cache,
        breaker._failures,
    )
    yield contents
    for cache in contents():
        if cache:
            cache.clear()


def test_each_owner_registers_its_cache():
    names = {name for stage, name in cache_invalidators().callbacks if stage == MCP_CHANGED}
    assert names == OWNERS


def test_refresh_empties_every_cache(filled):
    assert all(filled())
    refresh_mcp_caches()
    assert not any(filled())


def test_a_failing_cache_does_not_keep_the_others(filled, monkeypatch, caplog):
    def broken():
        raise RuntimeError("cache backend down")

    monkeypatch.setitem(cache_invalidators().callbacks, (MCP_CHANGED, "mcp_server_configs"), broken)
    with caplog.at_level(logging.WARNING):
        refresh_mcp_caches()
    assert not any(filled()[1:])
    assert "mcp_server_configs: cache backend down" in caplog.text
