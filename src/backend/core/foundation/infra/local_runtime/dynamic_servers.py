"""Start the bundled MCP servers an execution selects, on the backend's lifecycle loop."""

from __future__ import annotations

import asyncio
import sys

from core.foundation.infra.local_runtime import readiness
from core.foundation.infra.local_runtime.startup import cloud_serves_tools
from core.foundation.infra.local_runtime.supervisor import supervisor
from extensions.mcp_servers._ports import package_name

_lock = asyncio.Lock()


async def ensure_dynamic_servers(bindings):
    if not cloud_serves_tools():
        return  # The local-only launcher already owns every bundled MCP.
    if not bindings:
        return
    # Isolated agents execute on worker loops. Process handles, the watchdog
    # and the serialization lock remain on the backend's lifecycle loop.
    current_loop = asyncio.get_running_loop()
    owner_loop = supervisor.watchdog.get_loop() if supervisor.watchdog is not None else current_loop
    if owner_loop is not current_loop:
        future = asyncio.run_coroutine_threadsafe(_start(bindings), owner_loop)
        await asyncio.wrap_future(future)
        return
    await _start(bindings)


async def _start(bindings):
    async with _lock:
        for sid, port in sorted(bindings):
            label = "plugin_mcp:" + sid
            if supervisor.running(label) is not None:
                continue
            if await readiness.tcp_port_ready("127.0.0.1", port):
                raise RuntimeError("local plugin MCP port is already owned by another process")
            module = f"extensions.mcp_servers.{package_name(sid)}.server"
            argv = [
                sys.executable,
                "-m",
                module,
                "--transport",
                "streamable-http",
                "--port",
                str(port),
            ]
            proc = await supervisor.spawn(label, argv)
            if proc is None:
                raise RuntimeError("local plugin MCP could not start")
            try:
                await readiness.wait_for_mcp_ports(
                    proc, {sid: port}, timeout=readiness.ready_timeout_seconds()
                )
                await readiness.list_mcp_tool_names(sid, port)
            except BaseException:
                await supervisor.discard(label, proc)
                raise
            supervisor.start_watchdog()
