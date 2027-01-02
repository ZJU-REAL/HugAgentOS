"""An assembly that fails on one server leaves none of the others connected."""

import asyncio
from types import SimpleNamespace

import pytest
from core.agent.assembly.capability_selection import McpServers
from core.agent.assembly.scope import AssemblyScope
from core.agent.assembly.tools import mcp_connections as module
from core.agent.mcp import discovery
from core.agent.mcp.cleanup import close_factory_clients_on_error


async def test_a_failed_client_server_closes_servers_still_connecting(monkeypatch):
    slow_started = asyncio.Event()
    leases = set()

    class Resource(SimpleNamespace):
        async def close(self, abort=False):
            leases.discard(self.name)

    async def discover_for_run(key, _cfg, **_kwargs):
        if key == "client":
            await slow_started.wait()
            raise RuntimeError("client went away")
        leases.add(key)
        try:
            slow_started.set()
            await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            leases.discard(key)  # as the pool does when its opener is cancelled
            raise
        return Resource(name=key, tools=[])

    monkeypatch.setattr(discovery, "discover_for_run", discover_for_run)
    monkeypatch.setattr(
        "core.foundation.harness.registry.host_runtime.ensure_native_servers", _nothing
    )
    monkeypatch.setattr("core.agent.mcp.callbacks.Interactions", lambda *_args: None)
    monkeypatch.setattr(
        "core.foundation.db.revisions.capability_revision.current_revision", lambda: 1
    )
    monkeypatch.setattr(
        module.loader_factory, "get_skill_loader", lambda: SimpleNamespace(load_all_metadata=dict)
    )
    request = SimpleNamespace(
        channel_origin=None,
        chat_id="c",
        isolated=False,
        plan_mode=False,
        automation_run=False,
        disable_tools=False,
        read_only=False,
        current_user_id="u",
        capability_scope="",
    )

    @close_factory_clients_on_error
    async def assemble():
        return await module.mcp_connections(
            request,
            AssemblyScope(),
            McpServers(configs={"client": {"client_session_lease": ("u",)}, "slow": {}}),
        )

    with pytest.raises(RuntimeError, match="Client MCP discovery failed"):
        await assemble()
    await asyncio.sleep(0.1)
    assert leases == set()


async def _nothing(*_args, **_kwargs):
    return None
