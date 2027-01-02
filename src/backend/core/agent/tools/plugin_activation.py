"""Progressive plugin runtime: atomic activation of deferred MCP servers and skills."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, AsyncIterator, Callable, Dict, Iterable, List, Optional

from agentscope.permission import PermissionBehavior, PermissionRule
from agentscope.tool._response import ToolChunk
from core.agent.assembly.tools.definitions import function_tool
from core.agent.assembly.tools.mcp_config import inject_runtime_headers
from core.agent.mcp import lifetime
from core.agent.mcp.callbacks import Interactions
from core.agent.mcp.cleanup import close_clients
from core.agent.tools.results import text_result
from core.capabilities.mcp.configured_servers import McpServerConfigService
from core.capabilities.plugins.progressive_loading import activation_history
from core.capabilities.plugins.progressive_loading.models import DeferredPlugin
from core.capabilities.skills.loading.toolkit_loader import RuntimeNamedSkillLoader
from core.capabilities.skills.local_folders import model_facing_skill_dir
from core.capabilities.skills.store.index import lists_from_metadata, runtime_loaders
from core.foundation.harness.registry import capability_runtime
from core.foundation.harness.registry.host_runtime import ensure_native_servers
from core.foundation.infra.concurrency.background import gather_or_cancel
from core.foundation.infra.failures import record_best_effort_failure
from core.ontology.enforcement.runtime_pack import register_runtime_asset_tags

logger = logging.getLogger(__name__)

_FAILURE_SITE = "core.agent.tools.plugin_activation:load_plugin"


@dataclass
class PluginRuntime:
    """What ``load_plugin`` works on in one run.

    Assembly fills the first part when it registers the tool; the second part is set once
    the agent exists. Loading a plugin changes the sets and lists in place.
    """

    user_id: Optional[str]
    chat_id: Optional[str]
    # The skill loader; None when the profile keeps skills elsewhere and only connects servers.
    loader: Any
    activated_slugs: set[str] = field(default_factory=set)
    connected_keys: set[str] = field(default_factory=set)
    allowed_skill_dirs: list[str] = field(default_factory=list)
    enabled_kb_ids: Optional[list[str]] = None
    channel_origin: Optional[Dict[str, Any]] = None
    reranker_enabled: bool = False
    # Whether someone can answer a server's questions during this run.
    approval_available: bool = False
    ontology_runtime: Optional[Dict[str, Any]] = None
    # The project's allowed capabilities, and the check that they are still in force.
    project_environment: Any = None
    project_environment_validate: Optional[Callable[[], Any]] = None
    # Whether the chat keeps the plugin for its later runs.
    persist: bool = True

    request: Any = None
    agent: Any = None
    toolkit: Any = None
    permission_context: Any = None
    # The run's clients, closed when it ends.
    close_list: Optional[list[Any]] = None
    read_only: bool = False
    # Desktop: the frozen capability run, its servers and the directory shown to the model.
    prepared_run: Any = None
    prepared_servers: Dict[str, dict] = field(default_factory=dict)
    plugin_directory: Optional[List[DeferredPlugin]] = None


class _Refused(Exception):
    """The plugin cannot be loaded; the message is the tool's answer."""


class _ActivationStage:
    """Collect one activation's clients and loaders, then commit or discard atomically."""

    def __init__(self, runtime: PluginRuntime) -> None:
        self._runtime = runtime
        self._live = runtime.toolkit.tool_groups[0]
        self._clients: List[Any] = []
        self.group = SimpleNamespace(tools=[], skills_or_loaders=[])
        self.skill_dirs: List[str] = []
        self.connected: set[str] = set(runtime.connected_keys)

    async def checkpoint(self) -> None:
        if self._runtime.prepared_run is not None:
            await asyncio.to_thread(capability_runtime.validate, self._runtime.prepared_run)

    def own(self, client: Any) -> None:
        """From here on a discarded stage closes ``client``."""
        self._clients.append(client)

    def add_clients(self, clients: Dict[str, Any]) -> None:
        """Offer the owned clients' tools, in the order the plugin lists its servers."""
        self._clients = list(clients.values())
        self.connected.update(clients)
        for client in self._clients:
            self.group.tools.extend(client.tools)

    async def discard(self) -> None:
        try:
            await close_clients(self._clients)
        finally:
            self._clients = []

    def commit(self) -> None:
        names = [t.name for t in [*self._live.tools, *self.group.tools]]
        if len(names) != len(set(names)):
            raise ValueError("Plugin tool name collision")
        self._live.tools.extend(self.group.tools)
        self._live.skills_or_loaders.extend(self.group.skills_or_loaders)
        # The toolkit serves dispatch from its frozen surface. Drop it in the
        # same step that changes the tool set, so the two can never disagree:
        # until the next model request re-freezes, lookups enumerate the live
        # groups, and that request publishes the new generation (schemas,
        # skill prompt, manifest).
        runtime = self._runtime
        invalidate_surface = getattr(runtime.toolkit, "invalidate_execution_surface", None)
        if invalidate_surface is not None:
            invalidate_surface()
        runtime.allowed_skill_dirs.extend(
            d for d in self.skill_dirs if d not in runtime.allowed_skill_dirs
        )
        runtime.connected_keys = self.connected
        if runtime.close_list is not None:
            runtime.close_list.extend(self._clients)
        self._clients = []


@asynccontextmanager
async def _activation_stage(runtime: PluginRuntime) -> AsyncIterator[_ActivationStage]:
    stage = _ActivationStage(runtime)
    try:
        yield stage
        stage.commit()
    except BaseException:
        await stage.discard()
        raise


def _find_plugin(
    deferred: Dict[str, DeferredPlugin], runtime: PluginRuntime, wanted: str
) -> DeferredPlugin:
    """The plugin the model named, by slug or name."""

    def named(plugins: Iterable[DeferredPlugin]) -> List[DeferredPlugin]:
        return [p for p in plugins if wanted == p.name or wanted.lower() == p.slug.lower()]

    if (exact := deferred.get(wanted)) is not None:
        return exact
    matches = named(deferred.values())
    if runtime.prepared_run is not None:
        directory = runtime.plugin_directory
        for found in (named(deferred.values() if directory is None else directory), matches):
            if len(found) > 1:
                slugs = "、".join(plugin.slug for plugin in found)
                raise _Refused("插件名称有多个来源，请使用目录中的完整标识：" + slugs)
    if matches:
        return matches[0]
    if wanted in runtime.activated_slugs:
        raise _Refused(f"插件「{wanted}」本会话已加载，无需重复调用。")
    known = "、".join(f"`{slug}`" for slug in sorted(deferred)) or "（无）"
    raise _Refused(f"未找到插件「{wanted}」。可加载的插件：{known}。")


async def _require_loadable(runtime: PluginRuntime, target: DeferredPlugin) -> None:
    """The project binds the plugin, it is not loaded yet, and the run can take it now."""
    if runtime.project_environment_validate is not None:
        await asyncio.to_thread(runtime.project_environment_validate)
    policy = runtime.project_environment
    if policy is not None and (
        target.install_id not in policy.plugin_ids
        or not set(target.skill_ids) <= policy.skill_ids
        or not {*target.mcp_ids, *target.bound_mcp_ids} <= policy.mcp_ids
    ):
        raise _Refused("此插件或其依赖未绑定到当前项目。")
    if target.slug in runtime.activated_slugs:
        raise _Refused(f"插件「{target.name}」本会话已加载，无需重复调用。")
    if not getattr(runtime.toolkit, "tool_groups", None):
        raise _Refused("插件加载器尚未就绪，请稍后重试。")
    prepared = runtime.prepared_run
    if prepared is not None:
        await asyncio.to_thread(capability_runtime.validate, prepared, user_id=runtime.user_id)
        await asyncio.to_thread(
            capability_runtime.validate_activation,
            prepared,
            target.capability_nodes,
            available_mcp=set(runtime.prepared_servers),
        )


def _configured_servers(user_id: Optional[str]) -> Dict[str, dict]:
    service = McpServerConfigService.get_instance()
    found = dict(service.get_all_servers(enabled_only=True))
    try:
        found.update(service.get_owned_servers(str(user_id or ""), enabled_only=False))
    except Exception as error:  # noqa: BLE001
        record_best_effort_failure(_FAILURE_SITE, error)
    return found


async def _connect_servers(
    runtime: PluginRuntime, stage: _ActivationStage, server_ids: List[str]
) -> None:
    """Connect the plugin's servers side by side; one that fails fails the activation."""
    if runtime.prepared_run is not None:
        available = runtime.prepared_servers
    else:
        available = await asyncio.to_thread(_configured_servers, runtime.user_id)
    configs = inject_runtime_headers(
        {key: cfg for key, cfg in available.items() if key in set(server_ids)},
        current_user_id=runtime.user_id,
        chat_id=runtime.chat_id,
        enabled_kb_ids=runtime.enabled_kb_ids,
        channel_origin=runtime.channel_origin,
        reranker_enabled=runtime.reranker_enabled,
    )
    request = runtime.request

    async def connect(key: str, cfg: dict) -> Any:
        client = None
        try:
            await stage.checkpoint()
            await ensure_native_servers({key: cfg})
            interactions = scope = None
            if request is not None:
                interactions = Interactions(
                    request, key, runtime.approval_available, agent=runtime.agent
                )
                scope = lifetime.chat_scope(request)
            client = await lifetime.discover(
                key,
                {**cfg, "read_only": runtime.read_only},
                interactions=interactions,
                scope=scope,
            )
            stage.own(client)
            await stage.checkpoint()
            return client
        except Exception as exc:  # noqa: BLE001
            logger.warning("[plugin-loader] MCP '%s' connect failed: %s", key, exc)
            return None

    connected = await gather_or_cancel(connect(key, cfg) for key, cfg in configs.items())
    clients = dict(zip(configs, connected))
    failed = [key for key, client in clients.items() if client is None]
    failed += [key for key in server_ids if key not in configs]
    await stage.checkpoint()
    if failed:
        raise RuntimeError("插件 MCP 服务不可用：" + "、".join(failed))
    stage.add_clients(clients)


def _load_skills(runtime: PluginRuntime, skill_ids: List[str]) -> tuple[dict, dict]:
    """``(metadata, {skill id: (loader, directory)})`` of the plugin's skills found here."""
    loader = runtime.loader
    try:
        metadata = loader.load_all_metadata() or {}
    except Exception:  # noqa: BLE001
        metadata = {}
    if runtime.prepared_run is None and lists_from_metadata(loader):
        found = runtime_loaders(loader, skill_ids)
        return metadata, {item.runtime_name: (item, item.directory) for item in found}
    built = {}
    for skill_id in skill_ids:
        try:
            directory = loader.get_skill_dir(skill_id)
        except Exception:  # noqa: BLE001
            directory = None
        if directory:
            skill_loader = RuntimeNamedSkillLoader(directory, skill_id, runtime.prepared_run)
            built[skill_id] = (skill_loader, directory)
    return metadata, built


async def _add_skills(
    runtime: PluginRuntime, stage: _ActivationStage, skill_ids: List[str]
) -> List[str]:
    """Stage the plugin's skills; one line per skill for the model."""
    metadata, built = await asyncio.to_thread(_load_skills, runtime, skill_ids)
    lines = []
    for skill_id in skill_ids:
        if skill_id not in built:
            continue
        skill_loader, directory = built[skill_id]
        stage.group.skills_or_loaders.append(skill_loader)
        stage.skill_dirs.append(directory)
        item = metadata.get(skill_id)
        shown = f"{model_facing_skill_dir(skill_id, directory)}/SKILL.md"
        lines.append(f"- `{skill_id}`：`{shown}` — {getattr(item, 'description', '') or ''}")
        try:
            register_runtime_asset_tags(
                runtime.ontology_runtime or {},
                kind="skill",
                asset_id=skill_id,
                tags=list(getattr(item, "tags", []) or []),
            )
        except Exception as error:  # noqa: BLE001
            record_best_effort_failure(_FAILURE_SITE, error)
    return lines


def _allow_tools(permission_context: Any, names: List[str]) -> None:
    """Trust the new tools as the run's first ones are: the permission layer decides each call."""
    if permission_context is None:
        return
    try:
        for name in names:
            rule = PermissionRule(
                tool_name=name,
                rule_content="",
                behavior=PermissionBehavior.ALLOW,
                source="jx_trusted",
            )
            permission_context.allow_rules.setdefault(name, []).append(rule)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[plugin-loader] allow_rules append failed: %s", exc)


async def activate_plugin(
    deferred: Dict[str, DeferredPlugin], runtime: PluginRuntime, plugin: str
) -> ToolChunk:
    """Activate every tool and skill of one plugin in the running agent, or none of them.

    Raises RuntimeError when one of its MCP servers cannot be reached.
    """
    try:
        target = _find_plugin(deferred, runtime, (plugin or "").strip().strip("`"))
        await _require_loadable(runtime, target)
    except _Refused as refusal:
        return text_result(str(refusal))

    skill_lines: List[str] = []
    async with _activation_stage(runtime) as stage:
        wanted = [*target.mcp_ids, *target.bound_mcp_ids]
        if missing := [key for key in wanted if key not in stage.connected]:
            await _connect_servers(runtime, stage, missing)
        if runtime.loader is not None and target.skill_ids:
            await stage.checkpoint()
            skill_lines = await _add_skills(runtime, stage, target.skill_ids)
        await stage.checkpoint()
        tool_names = [t.name for t in stage.group.tools if getattr(t, "name", None)]

    _allow_tools(runtime.permission_context, tool_names)
    runtime.activated_slugs.add(target.slug)
    if runtime.persist:
        await asyncio.to_thread(
            activation_history.record_plugin_activation, runtime.chat_id, [target.install_id]
        )

    parts = [f"插件「{target.name}」已加载。"]
    if tool_names:
        names = "、".join(f"`{name}`" for name in tool_names)
        parts.append("新增工具（下一步即可直接调用）：" + names)
    if skill_lines:
        parts.append(
            "新增技能（使用前必须先用 `view_text_file` 读取所列说明文件）：\n"
            + "\n".join(skill_lines)
        )
    if not tool_names and not skill_lines:
        parts.append("该插件本轮没有可加载的组件（可能均已被禁用）。")
    return text_result("\n".join(parts))


def register_load_plugin(
    toolkit: Any, deferred_by_slug: Dict[str, DeferredPlugin], runtime: PluginRuntime
) -> None:
    """Register the ``load_plugin`` progressive activation tool."""

    async def load_plugin(plugin: str) -> Any:
        """加载插件目录中列出的插件，激活其包含的全部工具与技能。

        Args:
            plugin: 插件目录里列出的插件标识（反引号内的 slug），也接受插件名称。
        """
        return await activate_plugin(deferred_by_slug, runtime, plugin)

    toolkit.append(function_tool(load_plugin))
