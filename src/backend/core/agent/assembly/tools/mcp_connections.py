"""Assembly stage: connect the run's MCP servers and gate their tools."""

from __future__ import annotations

import asyncio
from typing import Any, Iterable, Optional

from core.agent.assembly.capability_selection import McpServers
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope, logger
from core.agent.assembly.tools.assembled import AssembledTools
from core.agent.constants import MCP_MANIFEST_SOURCES
from core.agent.mcp import breaker, callbacks, discovery, lifetime
from core.agent.mcp.cleanup import own_factory_client
from core.agent.mcp.results import describe_error
from core.capabilities.skills.loading import loader_factory
from core.foundation.db.revisions import capability_revision
from core.foundation.harness.registry import host_runtime
from core.foundation.infra.concurrency.background import gather_or_cancel
from core.workspace.sandbox.constants import DOMAIN_APPROVAL
from core.workspace.sandbox.permissions.authority import ApprovalAuthority
from core.workspace.sandbox.permissions.tickets import PermissionIntent, ToolPermissionSpec

# Admin-declared per-tool policy (``admin_mcp_servers.extra_config.tool_permissions``):
# server annotations are only hints, so a tool that must be confirmed is declared by
# the platform side. ``ask_destructive`` is confirmed even under the "approve for me"
# preset; only "fully open" and trusted unattended runs answer it automatically.
_DECLARED_OPS = {"ask": "execute", "ask_destructive": "delete"}


def _gate_tools(resource, specs, op_for, *, kind, summary):
    """Route the tools ``op_for`` selects through the approval gate (never trusting annotations)."""
    for tool in resource.tools:
        op = op_for(tool)
        if op is None:
            continue
        if tool.name in specs:
            raise ValueError(f"Duplicate {kind} tool name")
        target = f"{resource.name}:{tool.name}"
        text = summary(tool)

        def resolve(_args, _runtime, target=target, op=op, text=text):
            return (
                PermissionIntent(
                    domain=DOMAIN_APPROVAL, action="execute", target=target, summary=text, op=op
                ),
            )

        key = f"{kind}-mcp:{target}" + ("" if kind == "client" else f":{op}")
        tool.dispatch_spec = specs[tool.name] = ToolPermissionSpec(key, resolve)


def _gate_declared_tools(resource, declared, specs):
    if isinstance(declared, dict) and declared:
        _gate_tools(
            resource,
            specs,
            lambda tool: _DECLARED_OPS.get(str(declared.get(tool.name) or "")),
            kind="declared",
            summary=lambda tool: f"运行「{resource.display_name}」的 {tool.name}",
        )


def _gate_client_tools(resource, specs):
    """Client-provided tools pass the ordinary approval gate (unless already declared stricter)."""
    _gate_tools(
        resource,
        specs,
        lambda tool: None if getattr(tool, "dispatch_spec", None) is not None else "execute",
        kind="client",
        summary=lambda tool: "Run client-provided tool",
    )


def _load_skills():
    """The skill loader with its metadata cache warm, so registration is fast (blocking)."""
    loader = loader_factory.get_skill_loader()
    loader.load_all_metadata()
    return loader


async def mcp_connections(
    request: AgentRequest, scope: AssemblyScope, servers: McpServers
) -> AssembledTools:
    """Connect the MCP servers and open the run's tool set with what they offer.

    Reads ``servers.configs``; a server that does not answer becomes a notice. Returns the
    ``tools`` the later stages fill: here its MCP resources, the tool names behind the user's
    picks, the skill loader and whether a confirmation can be shown.
    """
    tools = AssembledTools(loader=await asyncio.to_thread(_load_skills))
    scope.log_step("skill metadata pre-loaded")

    # Native tools and registry-governed MCP tools share the permission middleware.
    # Other MCP servers retain their own declared permission behavior.
    tools.channel_run = bool((request.channel_origin or {}).get("channel_id"))
    tools.approval_available = bool(
        request.chat_id is not None
        and not request.isolated
        and not request.plan_mode
        and not tools.channel_run
        and not request.automation_run
        and scope.authority is not ApprovalAuthority.CREDENTIAL
    )
    if not request.disable_tools and servers.configs:
        tools.mcp_resources = await _connect(
            request, scope, servers.configs, approval_available=tools.approval_available
        )
    specs = tools.native.client_permission_specs
    for resource in tools.mcp_resources:
        # Declared policy holds for every transport; client tools are then gated too.
        _gate_declared_tools(resource, resource.tool_permissions, specs)
        if resource.client_session_lease:
            _gate_client_tools(resource, specs)

    required = scope.required
    tools.connector_tool_names = _tool_names(tools.mcp_resources, servers.connector_keys)
    if servers.connector_keys and not tools.connector_tool_names:
        scope.notice("所选连接器连接失败或没有可调用工具：" + ", ".join(required.connector_ids))
    tools.plugin_tool_names = _tool_names(tools.mcp_resources, servers.plugin_keys)
    if required.plugin_id and not required.plugin_skill_ids and not tools.plugin_tool_names:
        scope.notice(f"所选插件「{required.plugin_name}」当前没有可执行能力。")
    return tools


def _tool_names(resources: Iterable[Any], server_keys: list[str]) -> list[str]:
    by_server = {resource.name: resource for resource in resources}
    return list(
        dict.fromkeys(
            tool.name for key in server_keys if key in by_server for tool in by_server[key].tools
        )
    )


async def _connect(
    request: AgentRequest,
    scope: AssemblyScope,
    configs: dict[str, dict],
    *,
    approval_available: bool,
) -> list[Any]:
    """Connect every server side by side; the ones that fail are left out and reported."""
    skipped: dict[str, breaker.ServerSkipped] = {}
    # One read for every server of this assembly.
    revision = await asyncio.to_thread(capability_revision.current_revision)

    async def load(key: str, config: dict) -> Optional[Any]:
        config = {**config, "read_only": request.read_only}
        try:
            if config.get("schema_source") not in MCP_MANIFEST_SOURCES:
                await host_runtime.ensure_native_servers({key: config})
            resource = await discovery.discover_for_run(
                key,
                config,
                user=request.current_user_id,
                interactions=callbacks.Interactions(request, key, approval_available),
                scope=lifetime.chat_scope(request),
                revision=revision,
            )
            resource.client_session_lease = config.get("client_session_lease")
            resource.display_name = config.get("display_name") or key
            resource.tool_permissions = config.get("tool_permissions") or {}
            return own_factory_client(resource)
        except asyncio.CancelledError:
            raise
        except breaker.ServerSkipped as exc:
            logger.info("MCP %s skipped: %s", key, exc)
            skipped[key] = exc
        except Exception as exc:
            if config.get("client_session_lease"):
                logger.warning("Client MCP discovery failed: %s", type(exc).__name__)
                raise RuntimeError("Client MCP discovery failed") from None
            target = str(config.get("url") or config.get("command") or "").split("?", 1)[0]
            logger.warning(
                "MCP %s discovery failed (%s %s): %s",
                key,
                config.get("transport") or "stdio",
                target,
                describe_error(exc),
            )
        return None

    results = await gather_or_cancel(load(key, config) for key, config in configs.items())
    failed = [
        key for key, resource in zip(configs, results) if resource is None and key not in skipped
    ]
    if failed:
        scope.notice("以下 MCP 服务连接失败，本轮无法使用其工具：" + "、".join(failed))
    if skipped:
        scope.notice(
            "以下 MCP 服务近期连接失败，本轮暂时跳过："
            + "、".join(f"{key}（{exc.retry}）" for key, exc in skipped.items())
        )
    return [resource for resource in results if resource is not None]
