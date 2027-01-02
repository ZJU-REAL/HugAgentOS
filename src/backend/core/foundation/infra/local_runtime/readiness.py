"""Whether a local sidecar is really serving: its port answers, and an MCP lists its tools."""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from urllib.parse import urlsplit

from core.foundation.config.settings import settings
from core.foundation.infra.failures import record_best_effort_failure


def script_runner_port() -> int:
    """Return the local runner port from the already-resolved settings URL."""
    raw = settings.sandbox.runner_url
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as exc:
        raise RuntimeError(f"SANDBOX_RUNNER_URL 无效：{raw!r}") from exc
    # The managed uvicorn child binds plain HTTP on IPv4 loopback.
    if parsed.scheme != "http" or parsed.hostname not in {
        "127.0.0.1",
        "localhost",
    }:
        raise RuntimeError("本机模式 SANDBOX_RUNNER_URL 必须指向 loopback：http://127.0.0.1:<port>")
    if port is None or port == 0:
        raise RuntimeError(f"SANDBOX_RUNNER_URL 缺少端口：{raw!r}")
    return port


def ready_timeout_seconds() -> float:
    raw = os.getenv("LOCAL_SIDECAR_READY_TIMEOUT_SECONDS", "30")
    try:
        return max(1.0, float(raw))
    except (TypeError, ValueError):
        return 30.0


async def tcp_port_ready(host: str, port: int) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=0.5)
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
        return True
    except (OSError, asyncio.TimeoutError):
        return False


async def http_port_ready(host: str, port: int) -> bool:
    """Wait for an HTTP response before disconnecting a new MCP listener.

    A connect-and-close probe can abort Windows Proactor's pending AcceptEx and
    permanently stop that listener. Receiving response headers proves the server
    accepted the connection; a missing root route (404/405) is still ready.
    """
    writer = None
    try:
        async with asyncio.timeout(2.0):
            reader, writer = await asyncio.open_connection(host, port)
            writer.write(
                f"HEAD / HTTP/1.1\r\nHost: {host}:{port}\r\n"
                "Connection: close\r\n\r\n".encode("ascii")
            )
            await writer.drain()
            headers = await reader.readuntil(b"\r\n\r\n")
            return headers.startswith((b"HTTP/1.0 ", b"HTTP/1.1 "))
    except (OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        return False
    finally:
        if writer is not None:
            writer.close()
            with contextlib.suppress(OSError, TimeoutError):
                await asyncio.wait_for(writer.wait_closed(), timeout=0.5)


async def wait_for_mcp_ports(
    launcher: "asyncio.subprocess.Process",
    ports: dict[str, int],
    *,
    timeout: float,
) -> None:
    """Wait until every launchable local MCP server is accepting connections."""
    deadline = time.monotonic() + timeout
    pending = dict(ports)
    while pending and time.monotonic() < deadline:
        if launcher.returncode is not None:
            raise RuntimeError(f"MCP 启动器提前退出（exit={launcher.returncode}）")
        checks = await asyncio.gather(
            *(http_port_ready("127.0.0.1", port) for port in pending.values())
        )
        pending = {
            server_id: port
            for (server_id, port), ready in zip(pending.items(), checks)
            if not ready
        }
        if pending:
            await asyncio.sleep(0.2)
    if pending:
        details = ", ".join(f"{server_id}:{port}" for server_id, port in pending.items())
        raise RuntimeError(f"MCP 服务未在 {timeout:.0f} 秒内就绪：{details}")


async def list_mcp_tool_names(server_id: str, port: int) -> set[str]:
    """Use the production MCP client to verify a server's actual tool list."""
    from core.foundation.harness.registry.mcp_services import discover_tools

    client = await discover_tools(
        server_id,
        {
            "transport": "streamable_http",
            "url": f"http://127.0.0.1:{port}/mcp/",
            "transport_timeout": 5,
        },
    )
    try:
        return {str(name) for tool in client.tools if (name := getattr(tool, "name", None))}
    finally:
        try:
            await client.close()
        except asyncio.CancelledError:
            # Some MCP transports use cancellation internally while closing; suppress
            # that, but preserve cancellation of the application startup task itself.
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise
        except Exception as fallback_error:  # noqa: BLE001 — readiness result is already known
            record_best_effort_failure(
                "core.foundation.infra.local_runtime.readiness:list_mcp_tool_names", fallback_error
            )
