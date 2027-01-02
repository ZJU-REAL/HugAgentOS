"""Authorized cloud gateway invocation, separate from manifest discovery."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

import httpx
from agentscope.message import TextBlock, ToolResultState
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import ToolBase, ToolChunk
from core.foundation.harness.constants import UPLOAD_OPTIONS_HEADER, UPLOAD_SCHEMA_HEADER
from core.foundation.harness.registry import host_identity, run_capabilities
from core.foundation.harness.registry.gateway_tools import (
    local_tool_result,
    receipt_operations,
    result_localizer,
    upload_channel,
)
from core.foundation.harness.tool_call_context import CURRENT_TOOL_EFFECT
from core.foundation.infra.concurrency.loop_local import loop_local
from core.foundation.infra.hashing import stable_json_hash
from core.workspace.sandbox.permissions.tickets import (
    CURRENT_PERMISSION_TICKET,
    PermissionEnforcementError,
)
from extensions.mcp_servers.registry import permission_specs

_DESKTOP_GATEWAY_PATH = "/api/v1/desktop/capability/gateway/"

_shared_clients = loop_local(httpx.AsyncClient, stale=lambda client: client.is_closed)


@asynccontextmanager
async def _http(transport):
    if transport is not None:
        async with httpx.AsyncClient(transport=transport) as client:
            yield client
        return
    yield _shared_clients.get()


def _clear_bridge_for(captured):
    with host_identity.account_scope(captured):
        host_identity.clear_state()


def _localize_for(captured, localize, data, kwargs, headers):
    with host_identity.account_scope(captured):
        localize(data, captured["cloud_base"], kwargs, headers)


@dataclass(frozen=True)
class GatewayEndpoint:
    """Where the tools of one cloud-served MCP server are invoked."""

    server: str
    invoke_url: str
    schema_hash: str
    headers: Dict[str, str] = field(default_factory=dict)
    timeout: float = 120.0
    # The plugin the server belongs to; some of its tools also work on this device.
    plugin: str = ""
    transport: Any = None

    def sibling(self, name: str) -> str:
        """Another operation of the same server on the gateway."""
        return f"{self.invoke_url.rsplit('/', 1)[0]}/{name}"

    def http_timeout(self) -> httpx.Timeout:
        total = max(1.0, float(self.timeout or 120.0))
        return httpx.Timeout(
            connect=min(10.0, total), read=total, write=min(60.0, total), pool=min(10.0, total)
        )

    def cloud_base(self) -> Optional[str]:
        """The desktop's cloud, when the gateway is reached with this device's account."""
        if (
            not run_capabilities.has_run_capabilities()
            or _DESKTOP_GATEWAY_PATH not in self.invoke_url
        ):
            return None
        return self.invoke_url.split(_DESKTOP_GATEWAY_PATH, 1)[0]


@dataclass
class _Invocation:
    """One call on its way to the gateway."""

    arguments: Dict[str, Any]
    headers: Dict[str, str]
    # The desktop account the call was started under; it must still be signed in at every step.
    account: Optional[Dict[str, str]] = None

    def require_account(self) -> None:
        if self.account is not None:
            host_identity.require_current_account(self.account)

    async def reject_account(self) -> None:
        """The cloud refused the account's token: stop using it."""
        if self.account is not None:
            await asyncio.to_thread(_clear_bridge_for, self.account)


class GatewayMCPTool(ToolBase):
    """MCP-shaped tool built from a cloud-owned runtime manifest snapshot."""

    is_mcp = True
    is_state_injected = False
    is_external_tool = False
    is_concurrency_safe = False

    def __init__(self, tool: dict, endpoint: GatewayEndpoint) -> None:
        super().__init__()
        self._endpoint = endpoint
        self.mcp_name = endpoint.server
        self.name = tool["name"]
        self.description = tool.get("description") or ""
        schema = dict(tool.get("inputSchema") or {})
        schema.setdefault("type", "object")
        schema.setdefault("properties", {})
        schema.setdefault("required", [])
        self.input_schema = schema
        self.is_read_only = bool(tool.get("annotations", {}).get("readOnlyHint"))

    async def check_permissions(self, *_args: Any, **_kwargs: Any) -> PermissionDecision:
        if self.is_read_only:
            return PermissionDecision(
                behavior=PermissionBehavior.ALLOW,
                message="This is a read-only MCP tool. Allowing execution.",
            )
        return PermissionDecision(
            behavior=PermissionBehavior.ASK,
            message="MCP tools must be explicitly allowed by the user.",
        )

    async def call(self, **kwargs: Any) -> ToolChunk:
        self._require_ticket(kwargs)
        invocation = self._prepare(kwargs)
        local_result = None
        if invocation.account is not None:
            try:
                local_result = await self._run_locally(invocation)
            except ValueError as exc:
                return ToolChunk(content=[TextBlock(text=str(exc))], state=ToolResultState.ERROR)
            invocation.require_account()
            if local_result is not None and not local_result.metadata.get("merge_cloud"):
                return local_result

        invocation.headers["accept-encoding"] = "identity"
        url, body = await self._request(invocation)
        await self._remember_operation()
        try:
            async with _http(self._endpoint.transport) as client:
                response = await client.post(
                    url,
                    headers=invocation.headers,
                    timeout=self._endpoint.http_timeout(),
                    **body,
                )
            invocation.require_account()
            response.raise_for_status()
            chunk = await self._result(response, invocation)
        except (httpx.HTTPError, ValueError) as exc:
            return await self._failed(exc, invocation)
        return chunk if local_result is None else _merged(chunk, local_result)

    def _require_ticket(self, arguments: Dict[str, Any]) -> None:
        """A governed tool runs only under the ticket issued for exactly these arguments."""
        spec = permission_specs(self.mcp_name).get(self.name)
        if spec is None:
            return
        ticket = CURRENT_PERMISSION_TICKET.get()
        if (
            ticket is None
            or not ticket.active
            or ticket.tool_name != self.name
            or ticket.spec_key != spec.key
            or ticket.args_hash != stable_json_hash(arguments)
        ):
            raise PermissionEnforcementError("云端空间工具缺少匹配的预执行授权票据")

    def _prepare(self, arguments: Dict[str, Any]) -> _Invocation:
        headers = {**self._endpoint.headers, **host_identity.context_headers()}
        invocation = _Invocation(arguments, headers)
        if (cloud_base := self._endpoint.cloud_base()) is not None:
            token = str(headers.get("Authorization") or "").removeprefix("Bearer ")
            invocation.account = {"cloud_base": cloud_base, "token": token}
            invocation.require_account()
            headers.update(host_identity.cloud_headers(host_identity.get_state()))
        return invocation

    async def _run_locally(self, invocation: _Invocation) -> Optional[ToolChunk]:
        """What the plugin's tool does on this device, once the cloud confirms it may."""

        async def authorize() -> None:
            async with _http(self._endpoint.transport) as client:
                reply = await client.post(
                    self._endpoint.sibling("authorize"),
                    headers=invocation.headers,
                    timeout=15.0,
                    json={
                        "tool_name": self.name,
                        "schema_hash": self._endpoint.schema_hash,
                        "operation_id": invocation.arguments.get("tool_effect_id")
                        or "authorization",
                    },
                )
            invocation.require_account()
            if reply.status_code in (401, 403):
                await invocation.reject_account()
            if not reply.is_success:
                raise ValueError("本机任务工具授权已变更或不可用，请同步云端能力后重试")

        return await local_tool_result(
            self._endpoint.plugin,
            self.name,
            invocation.arguments,
            invocation.headers,
            authorize=authorize,
        )

    async def _request(self, invocation: _Invocation) -> tuple[str, Dict[str, Any]]:
        """``(url, body)``; a tool that sends files uploads them on a channel of its own."""
        endpoint = self._endpoint
        channel = upload_channel(endpoint.plugin, self.name) if invocation.account else None
        if channel is None:
            return endpoint.invoke_url, {
                "json": {
                    "tool_name": self.name,
                    "arguments": invocation.arguments,
                    "schema_hash": endpoint.schema_hash,
                }
            }
        content, options = await channel.package(invocation.arguments, invocation.headers)
        invocation.require_account()
        invocation.headers.update(
            {
                "content-type": channel.content_type,
                UPLOAD_OPTIONS_HEADER: options,
                UPLOAD_SCHEMA_HEADER: endpoint.schema_hash,
            }
        )
        return endpoint.sibling(channel.endpoint), {"content": content}

    async def _remember_operation(self) -> None:
        """Keep where a write went, so an interrupted run can look its outcome up."""
        operations, effect = receipt_operations(self.name), CURRENT_TOOL_EFFECT.get()
        if operations is None or effect is None:
            return
        endpoint = self._endpoint
        await asyncio.to_thread(
            operations.remember, effect, self.mcp_name, endpoint.invoke_url, endpoint.schema_hash
        )

    async def _result(self, response: httpx.Response, invocation: _Invocation) -> ToolChunk:
        payload = response.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise ValueError("cloud gateway returned no tool result")
        if invocation.account is not None:
            if (localize := result_localizer(self._endpoint.plugin, self.name)) is not None:
                await asyncio.to_thread(
                    _localize_for,
                    invocation.account,
                    localize,
                    data,
                    invocation.arguments,
                    invocation.headers,
                )
        chunk = ToolChunk.model_validate(data)
        chunk.metadata.setdefault("origin", "cloud")
        chunk.metadata.setdefault("mcp_server_id", self.mcp_name)
        return chunk

    async def _failed(self, exc: Exception, invocation: _Invocation) -> ToolChunk:
        """A write that may have happened stops the task; everything else raises for the model."""
        status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
        may_have_run = status is None or status >= 500 or status == 422
        if not self.is_read_only and may_have_run:
            return self._unknown_outcome()
        if isinstance(exc, httpx.TimeoutException):
            raise RuntimeError(f"云端工具 {self.name} 调用超时，请稍后重试") from exc
        if status is None:
            raise RuntimeError(f"云端工具 {self.name} 返回异常，请稍后重试") from exc
        if status in (401, 403):
            await invocation.reject_account()
        if status == 409:
            if invocation.account is not None:
                host_identity.notify_cloud_changed()
            raise RuntimeError(f"云端工具 {self.name} 已更新，正在同步最新能力，请重试") from exc
        raise RuntimeError(f"云端工具 {self.name} 暂时不可用（HTTP {status}）") from exc

    def _unknown_outcome(self) -> ToolChunk:
        return ToolChunk(
            content=[
                TextBlock(text="云端写操作的结果未知，已停止任务。请先核对云端结果，避免重复执行。")
            ],
            state=ToolResultState.ERROR,
            metadata={
                "origin": "cloud",
                "mcp_server_id": self.mcp_name,
                "gateway_outcome_unknown": True,
            },
        )


def _merged(cloud: ToolChunk, local: ToolChunk) -> ToolChunk:
    """One answer for a tool that did part of its work in the cloud and part on this device."""
    cloud.content = [
        TextBlock(text="云端任务："),
        *cloud.content,
        TextBlock(text="本机任务："),
        *local.content,
    ]
    cloud.metadata["origin"] = "mixed"
    return cloud
