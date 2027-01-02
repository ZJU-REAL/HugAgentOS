"""Connect to an MCP server once, to test it and capture the tools it lists."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List

import httpx2
from core.capabilities.mcp.server_config import server_config
from core.capabilities.mcp.tool_metadata import snapshot_tool
from core.foundation.db.models import AdminMcpServer
from core.foundation.db.threads import run_in_session
from core.foundation.harness.registry.build_governance import validate_build
from core.foundation.harness.registry.mcp_services import discover_tools

_PROBE_TIMEOUT_S = 10.0
_REMOTE_PROBE_TIMEOUT_S = 60.0


def _ontology_tags(extra: Dict[str, Any]) -> List[str]:
    """Tags of the server and of its single tools, as the build check expects them."""
    tags = {str(t).strip() for t in (extra.get("ontology_tags") or [])}
    if isinstance(extra.get("tool_tags"), dict):
        for tool_tags in extra["tool_tags"].values():
            if isinstance(tool_tags, list):
                tags.update(str(t).strip() for t in tool_tags)
    return sorted(tags - {""})


async def _check_build(row: AdminMcpServer, tools: List[Dict[str, Any]]) -> None:
    report = await run_in_session(
        validate_build,
        asset_type="tool",
        name=row.display_name,
        description=row.description or "",
        tool_names=[item["name"] for item in tools],
        tool_schemas={item["name"]: item["inputSchema"] for item in tools},
        ontology_tags=_ontology_tags(row.extra_config or {}),
    )
    if not report.valid:
        messages = "; ".join(item.message for item in report.errors)
        raise RuntimeError(f"构建校验失败：{messages}")


async def _list_tools(row: AdminMcpServer, cfg: Dict[str, Any], *, validate: bool) -> None:
    """Connect, and store the tools the server lists on ``row``."""
    if row.transport not in ("stdio", "streamable_http", "sse"):
        raise RuntimeError(f"Unknown transport: {row.transport}")
    resource = await discover_tools(row.server_id, cfg)
    try:
        row.tools_json = [snapshot_tool(tool) for tool in (resource.descriptors or [])]
        if validate and row.tools_json:
            await _check_build(row, row.tools_json)
    finally:
        await resource.close()


async def probe_mcp_connectivity(
    row: AdminMcpServer,
    *,
    validate: bool = False,
    oauth_provider: Any = None,
    timeout_seconds: float | None = None,
) -> tuple[bool, str]:
    if timeout_seconds is None:
        timeout_seconds = (
            _REMOTE_PROBE_TIMEOUT_S
            if row.transport in ("streamable_http", "sse")
            else _PROBE_TIMEOUT_S
        )
    cfg = server_config(row)
    cfg["discovery_timeout"] = timeout_seconds
    if oauth_provider is not None:
        cfg["oauth_provider"] = oauth_provider

    try:
        await asyncio.wait_for(_list_tools(row, cfg, validate=validate), timeout=timeout_seconds)
        return True, ""
    except asyncio.TimeoutError:
        return False, f"连接超时（> {timeout_seconds:.0f}s）"
    except BaseException as exc:
        current_task = asyncio.current_task()
        if (
            isinstance(exc, asyncio.CancelledError)
            and current_task is not None
            and current_task.cancelling() > 0
        ):
            raise
        return False, _format_mcp_probe_exception(exc)


def _format_mcp_probe_exception(exc: BaseException) -> str:
    queue, fallback = [exc], ""
    while queue:
        current = queue.pop(0)
        if nested := getattr(current, "exceptions", None):
            queue[0:0] = list(nested)
            continue
        message = str(current).strip()
        lowered = message.lower()
        if isinstance(current, (asyncio.CancelledError, GeneratorExit)) or any(
            m in lowered
            for m in ("cancel scope", "cancelled via", "canceled via", "generator didn't stop")
        ):
            continue
        if isinstance(current, httpx2.HTTPStatusError) and current.response is not None:
            status, reason = current.response.status_code, current.response.reason_phrase
            if status in (401, 403):
                return f"远端 MCP 返回 {status} {reason}，请检查鉴权设置和 Token"
            return f"远端 MCP 返回 HTTP {status} {reason}"
        if isinstance(current, httpx2.ConnectError):
            return "无法连接远端 MCP，请检查地址、网络和服务状态"
        if message:
            return f"{type(current).__name__}: {message}"
        fallback = fallback or type(current).__name__
    return fallback or "MCP 连接被中断，请稍后重试"
