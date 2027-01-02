"""Hybrid native services start only for an owned, selected local package."""

import asyncio
from types import SimpleNamespace

import core.foundation.infra.local_runtime.dynamic_servers as dynamic_servers
import core.foundation.infra.local_runtime.readiness as readiness
import core.foundation.infra.local_runtime.supervisor as module
import features.desktop.local.plugins.sidecars as native
import pytest
from core.foundation.config.mcp_config import mcp_http_url as _mcp_http_url


@pytest.fixture
def supervisor(monkeypatch):
    fresh = module.SidecarSupervisor()
    monkeypatch.setattr(dynamic_servers, "supervisor", fresh)
    monkeypatch.setattr(module, "child_env", lambda: {})
    monkeypatch.setattr(module, "no_window_kwargs", lambda: {})
    return fresh


@pytest.mark.asyncio
async def test_owned_bundled_server_is_supervised_once(supervisor, monkeypatch):
    calls = []
    proc = SimpleNamespace(returncode=None, pid=99)
    import importlib
    config = importlib.import_module("core.foundation.config.settings")
    monkeypatch.setattr(config, "settings", SimpleNamespace(
        deploy=SimpleNamespace(is_local=True), server=SimpleNamespace(mcp_host="127.0.0.1")
    ))
    monkeypatch.setattr(dynamic_servers, "_lock", asyncio.Lock())
    monkeypatch.setattr(dynamic_servers, "cloud_serves_tools", lambda: True)
    async def port(*args): return False
    async def spawn(label, argv):
        calls.append((label, argv)); supervisor.procs.append((label, proc)); return proc
    async def ready(*args, **kwargs): calls.append("ready")
    async def tools(*args): return {"browser_open"}
    monkeypatch.setattr(readiness, "tcp_port_ready", port)
    monkeypatch.setattr(supervisor, "spawn", spawn)
    monkeypatch.setattr(readiness, "wait_for_mcp_ports", ready)
    monkeypatch.setattr(readiness, "list_mcp_tool_names", tools)
    monkeypatch.setattr(supervisor, "start_watchdog", lambda: calls.append("watchdog"))
    cfg = {"url": _mcp_http_url("browser_runtime"), "origin": "local_plugin",
           "execution_scope": "local", "owner_user_id": "owner"}
    await native.ensure_native_servers({"owned": cfg})
    owner_loop = asyncio.get_running_loop()
    monkeypatch.setattr(supervisor, "watchdog", SimpleNamespace(get_loop=lambda: owner_loop))
    await asyncio.to_thread(lambda: asyncio.run(native.ensure_native_servers({"owned": cfg})))
    assert sum(isinstance(c, tuple) for c in calls) == 1
    assert calls[0][1][2] == "extensions.mcp_servers.browser_runtime_mcp.server"
    assert "ready" in calls and "watchdog" in calls
    for changed in [{"origin": "cloud"}, {"owner_user_id": None},
                    {"url": "https://third-party.example/mcp"}, {"execution_scope": "cloud"}]:
        assert not native.native_bindings({"ignored": {**cfg, **changed}})

    supervisor.procs.clear()
    async def occupied(*args): return True
    monkeypatch.setattr(readiness, "tcp_port_ready", occupied)
    with pytest.raises(RuntimeError, match="another process"):
        await native.ensure_native_servers({"owned": cfg})


@pytest.mark.asyncio
async def test_demand_spawn_and_watchdog_reuse_one_lifecycle_owner(supervisor, monkeypatch):
    spawned = []
    proc = SimpleNamespace(returncode=None, pid=55)
    async def create(*args, **kwargs):
        await asyncio.sleep(0)
        spawned.append(args)
        return proc
    monkeypatch.setattr(module.asyncio, "create_subprocess_exec", create)
    argv = ["python", "-m", "extensions.mcp_servers.browser_runtime_mcp.server"]
    # A demand activation during watchdog backoff is allowed to replace the
    # dead child. The watchdog's captured restart then reuses that same child.
    supervisor.specs["plugin_mcp:browser_runtime"] = argv
    first, second = await asyncio.gather(
        supervisor.spawn("plugin_mcp:browser_runtime", argv),
        supervisor.spawn("plugin_mcp:browser_runtime", argv, require_registered=True),
    )
    assert first is second is proc and len(spawned) == 1
    supervisor.specs.clear()
    assert await supervisor.spawn("plugin_mcp:browser_runtime", argv, require_registered=True) is None
    assert len(spawned) == 1


@pytest.mark.asyncio
async def test_failed_start_cleanup_has_kill_fallback_and_revokes_restart(supervisor, monkeypatch):
    calls = []
    class Child:
        returncode = None
        def terminate(self): calls.append("terminate")
        def kill(self): calls.append("kill"); self.returncode = -9
        async def wait(self): return self.returncode
    proc = Child()
    supervisor.procs.append(("plugin_mcp:test", proc))
    supervisor.specs["plugin_mcp:test"] = ["test"]
    async def wait_for(awaitable, timeout):
        calls.append(timeout)
        if "kill" not in calls:
            awaitable.close()
            raise asyncio.TimeoutError
        return await awaitable
    monkeypatch.setattr(module.asyncio, "wait_for", wait_for)
    await supervisor.discard("plugin_mcp:test", proc)
    assert calls == ["terminate", 5, "kill", 5]
    assert not supervisor.procs and "plugin_mcp:test" not in supervisor.specs


@pytest.mark.asyncio
async def test_shutdown_reaps_spawn_in_flight(supervisor, monkeypatch):
    monkeypatch.setattr(module.os, "name", "posix")
    entered, resume = asyncio.Event(), asyncio.Event()
    class Child:
        pid, returncode = 56, None
        def send_signal(self, signal): self.returncode = -15
        async def wait(self): return self.returncode
    proc = Child()
    async def create(*args, **kwargs):
        entered.set()
        await resume.wait()
        return proc
    monkeypatch.setattr(module.asyncio, "create_subprocess_exec", create)
    spawn = asyncio.create_task(supervisor.spawn("pending", ["python"]))
    await entered.wait()
    shutdown = asyncio.create_task(supervisor.stop())
    await asyncio.sleep(0)
    assert supervisor.shutting_down and not shutdown.done()
    resume.set()
    await asyncio.gather(spawn, shutdown)
    assert proc.returncode == -15 and not supervisor.procs
    assert await supervisor.spawn("pending", ["python"]) is None
