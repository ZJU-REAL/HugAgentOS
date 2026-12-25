"""Agent assembly phase: bind the run's MCP servers and gate their tools."""

from __future__ import annotations

import asyncio
from typing import List

from core.capabilities.skills import loader_factory
from core.infra.task_lifecycle import cancel_and_join
from core.llm.factory.defaults import _SKILL_INSTRUCTION_TEMPLATE
from core.llm.factory.models import RequiredCapabilities
from core.llm.factory.request import AgentRequest
from core.llm.mcp.manager import own_factory_client
from core.llm.factory.tools.definitions import ToolAssembly
from core.sandbox.permissions.authority import ApprovalAuthority


# Admin-declared per-tool policy (``admin_mcp_servers.extra_config.tool_permissions``):
# server annotations are only hints, so a tool that must be confirmed is declared by
# the platform side. ``ask_destructive`` is confirmed even under the "approve for me"
# preset; only "fully open" and trusted unattended runs answer it automatically.
_DECLARED_OPS = {"ask": "execute", "ask_destructive": "delete"}


def _gate_tools(resource, specs, op_for, *, kind, summary):
    """Route the tools ``op_for`` selects through the approval gate (never trusting annotations)."""
    from core.sandbox.permissions.dispatch_models import PermissionIntent, ToolPermissionSpec
    from core.sandbox.constants import DOMAIN_APPROVAL

    for tool in resource.tools:
        op = op_for(tool)
        if op is None:
            continue
        if tool.name in specs:
            raise ValueError(f"Duplicate {kind} tool name")
        target = f"{resource.name}:{tool.name}"
        text = summary(tool)

        def resolve(_args, _runtime, target=target, op=op, text=text):
            return (PermissionIntent(domain=DOMAIN_APPROVAL, action="execute", target=target,
                                     summary=text, op=op),)

        key = f"{kind}-mcp:{target}" + ("" if kind == "client" else f":{op}")
        tool.dispatch_spec = specs[tool.name] = ToolPermissionSpec(key, resolve)


def _gate_declared_tools(resource, declared, specs):
    if isinstance(declared, dict) and declared:
        _gate_tools(resource, specs, lambda tool: _DECLARED_OPS.get(str(declared.get(tool.name) or "")),
                    kind="declared", summary=lambda tool: f"运行「{resource.display_name}」的 {tool.name}")


def _gate_client_tools(resource, specs):
    """Client-provided tools pass the ordinary approval gate (unless already declared stricter)."""
    _gate_tools(resource, specs,
                lambda tool: None if getattr(tool, "dispatch_spec", None) is not None else "execute",
                kind="client", summary=lambda tool: "Run client-provided tool")


async def mcp_connections(
    request: AgentRequest,
    *,
    _authority,
    _elapsed,
    _log,
    _note_unavailable,
    required: RequiredCapabilities,
    _required_connector_server_keys,
    _required_plugin_server_keys,
    enabled_mcp_keys,
    enabled_servers,
):
    def _preload_skill_metadata():
        """Pre-warm skill metadata cache so registration is fast."""
        loader = loader_factory.get_skill_loader()
        loader.load_all_metadata()
        return loader

    loader = await asyncio.to_thread(_preload_skill_metadata)
    _log.info("[factory] +%s skill metadata pre-loaded", _elapsed())

    mcp_resources = []
    toolkit = ToolAssembly()

    # Native tools and registry-governed MCP tools share the permission middleware.
    # Other MCP servers retain their own declared permission behavior.
    _is_channel_run = bool((request.channel_origin or {}).get("channel_id"))
    _tool_approval_available = bool(
        request.chat_id is not None
        and not request.isolated
        and not request.plan_mode
        and not _is_channel_run
        and not request.automation_run
        and _authority is not ApprovalAuthority.CREDENTIAL
    )

    if not request.disable_tools and enabled_servers:
        from core.llm.constants import MCP_MANIFEST_SOURCES
        from core.llm.mcp.discovery import ServerSkipped, discover_for_run
        from core.llm.mcp.results import describe_error
        from core.harness.registry.local_publication import ensure_native_servers

        async def load(key, cfg):
            cfg = {**cfg, "read_only": request.read_only}
            try:
                if cfg.get("schema_source") not in MCP_MANIFEST_SOURCES:
                    await ensure_native_servers({key: cfg})
                from core.llm.mcp.callbacks import Interactions
                interactions = Interactions(request, key, _tool_approval_available)
                # A chat's turns share its sessions across turns. An isolated run (sub-agent,
                # plan step, review pass) is a unit of work under its own capability scope:
                # it owns its sessions, so parallel children never share a stateful server
                # with each other or with the parent, and nothing it opened outlives it.
                scope = ((request.current_user_id, request.chat_id, request.capability_scope)
                         if request.current_user_id and request.chat_id and not request.isolated else None)
                resource = await discover_for_run(key, cfg, user=request.current_user_id,
                                                  interactions=interactions, scope=scope,
                                                  revision=revision)
                resource.client_session_lease = cfg.get("client_session_lease")
                resource.display_name = cfg.get("display_name") or key
                resource.tool_permissions = cfg.get("tool_permissions") or {}
                return own_factory_client(resource)
            except asyncio.CancelledError:
                raise
            except ServerSkipped as exc:
                _log.info("MCP %s skipped: %s", key, exc)
                skipped[key] = exc
                return None
            except Exception as exc:
                if cfg.get("client_session_lease"):
                    _log.warning("Client MCP discovery failed: %s", type(exc).__name__)
                    raise RuntimeError("Client MCP discovery failed") from None
                target = str(cfg.get("url") or cfg.get("command") or "").split("?", 1)[0]
                _log.warning("MCP %s discovery failed (%s %s): %s", key, cfg.get("transport") or "stdio", target,
                             describe_error(exc))
                return None

        skipped = {}
        from core.db.capability_revision import current_revision
        # One read for every server of this assembly.
        revision = await asyncio.to_thread(current_revision)
        loads = [asyncio.create_task(load(k, c)) for k, c in enabled_servers.items()]
        try:
            results = await asyncio.gather(*loads)
        except BaseException:
            # gather leaves the other connects running; one that finished after
            # the caller closed this assembly's clients would never be released.
            for task in loads:
                await cancel_and_join(task)
            raise
        mcp_resources = [resource for resource in results if resource is not None]
        failed = [key for key, resource in zip(enabled_servers, results)
                  if resource is None and key not in skipped]
        if failed:
            _note_unavailable("以下 MCP 服务连接失败，本轮无法使用其工具：" + "、".join(failed))
        if skipped:
            _note_unavailable("以下 MCP 服务近期连接失败，本轮暂时跳过："
                              + "、".join(f"{key}（{exc.retry}）" for key, exc in skipped.items()))

    for resource in mcp_resources:
        # Declared policy holds for every transport; client tools are then gated too.
        _gate_declared_tools(resource, resource.tool_permissions, toolkit.client_permission_specs)
        if resource.client_session_lease:
            _gate_client_tools(resource, toolkit.client_permission_specs)

    connected_clients = {resource.name: resource for resource in mcp_resources}

    def _mcp_tool_names_for_servers(server_keys: List[str]) -> List[str]:
        return list(dict.fromkeys(
            tool.name for key in server_keys if key in connected_clients
            for tool in connected_clients[key].tools
        ))

    _required_connector_tool_names = _mcp_tool_names_for_servers(_required_connector_server_keys)
    if _required_connector_server_keys and not _required_connector_tool_names:
        _note_unavailable(
            "所选连接器连接失败或没有可调用工具：" + ", ".join(required.connector_ids)
        )

    _required_plugin_mcp_tool_names = _mcp_tool_names_for_servers(_required_plugin_server_keys)
    if required.plugin_id and not required.plugin_skill_ids and not _required_plugin_mcp_tool_names:
        _note_unavailable(f"所选插件「{required.plugin_name}」当前没有可执行能力。")

    return (
        _SKILL_INSTRUCTION_TEMPLATE,
        _is_channel_run,
        _required_connector_tool_names,
        _required_plugin_mcp_tool_names,
        _tool_approval_available,
        mcp_resources,
        loader,
        toolkit,
    )
