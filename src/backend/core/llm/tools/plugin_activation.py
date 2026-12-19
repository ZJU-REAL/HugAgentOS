"""Progressive plugin runtime: atomic activation of deferred MCP servers and skills."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, Dict, List, Set

from core.capabilities.plugins.runtime import (
    activation_history as plugin_activation_history,
    models as plugin_runtime_models,
    resolution as plugin_resolution,
)
from core.llm.factory.tools.definitions import function_tool

logger = logging.getLogger(__name__)


class _ActivationStage:
    """Collect one activation's clients and loaders, then commit or discard atomically."""

    def __init__(self, toolkit: Any, runtime: Dict[str, Any], prepared: Any) -> None:
        self._toolkit = toolkit
        self._live = toolkit.tool_groups[0]
        self._runtime = runtime
        self._prepared = prepared
        self._staged_clients: List[Any] = []
        self.group = SimpleNamespace(tools=[], skills_or_loaders=[])
        self.skill_dirs: List[str] = []
        self.connected: Set[str] = set(runtime.setdefault("connected_keys", set()))

    async def checkpoint(self) -> None:
        if self._prepared is None:
            return
        from core.harness.registry.capability_runtime import validate

        await asyncio.to_thread(validate, self._prepared)

    def add_client(self, key: str, client: Any) -> None:
        self.group.tools.extend(client.tools)
        self.connected.add(key)
        self._staged_clients.append(client)

    async def discard(self) -> None:
        from core.llm.mcp.manager import close_clients

        try:
            await close_clients(self._staged_clients)
        finally:
            self._staged_clients.clear()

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
        invalidate_surface = getattr(self._toolkit, "invalidate_execution_surface", None)
        if invalidate_surface is not None:
            invalidate_surface()
        allowed = self._runtime.get("allowed_skill_dirs")
        if isinstance(allowed, list):
            allowed.extend(d for d in self.skill_dirs if d not in allowed)
        self._runtime["connected_keys"] = self.connected
        if isinstance(close_list := self._runtime.get("close_list"), list):
            close_list.extend(self._staged_clients)
        self._staged_clients.clear()


@asynccontextmanager
async def _activation_stage(toolkit: Any, runtime: Dict[str, Any], prepared: Any):
    stage = _ActivationStage(toolkit, runtime, prepared)
    try:
        yield stage
        stage.commit()
    except BaseException:
        await stage.discard()
        raise


def register_load_plugin(
    toolkit: Any, deferred_by_slug: Dict[str, plugin_runtime_models.DeferredPlugin], runtime: Dict[str, Any],
) -> None:
    """Register the ``load_plugin`` progressive activation tool."""
    from agentscope.message import TextBlock
    from agentscope.tool._response import ToolChunk

    def _text(msg: str) -> Any:
        return ToolChunk(content=[TextBlock(type="text", text=msg)])

    async def load_plugin(plugin: str) -> Any:
        """加载插件目录中列出的插件，激活其包含的全部工具与技能。

        Args:
            plugin: 插件目录里列出的插件标识（反引号内的 slug），也接受插件名称。
        """
        wanted = (plugin or "").strip().strip("`")
        matches = [
            item for slug, item in deferred_by_slug.items()
            if wanted == slug or wanted == item.name or wanted.lower() == slug.lower()
        ]
        exact = [item for slug, item in deferred_by_slug.items() if wanted == slug]
        prepared = runtime.get("prepared_run")
        if prepared is not None and not exact:
            dir_matches = [
                item for item in runtime.get("plugin_directory", deferred_by_slug.values())
                if wanted == item.name or wanted.lower() == item.slug.lower()
            ]
            if len(dir_matches) > 1:
                return _text("插件名称有多个来源，请使用目录中的完整标识：" + "、".join(i.slug for i in dir_matches))
        if prepared is not None and len(matches) > 1 and len(exact) != 1:
            return _text("插件名称有多个来源，请使用目录中的完整标识：" + "、".join(i.slug for i in matches))
        target = exact[0] if exact else (matches[0] if matches else None)
        activated: Set[str] = runtime.setdefault("activated_slugs", set())
        if target is None:
            if wanted in activated:
                return _text(f"插件「{wanted}」本会话已加载，无需重复调用。")
            known = "、".join(f"`{s}`" for s in sorted(deferred_by_slug)) or "（无）"
            return _text(f"未找到插件「{wanted}」。可加载的插件：{known}。")
        if (validate_env := runtime.get("project_environment_validate")) is not None:
            await asyncio.to_thread(validate_env)
        policy = runtime.get("project_environment")
        if policy is not None and (
            target.install_id not in policy.plugin_ids
            or not set(target.skill_ids) <= policy.skill_ids
            or not set([*target.mcp_ids, *target.bound_mcp_ids]) <= policy.mcp_ids
        ):
            return _text("此插件或其依赖未绑定到当前项目。")
        if target.slug in activated:
            return _text(f"插件「{target.name}」本会话已加载，无需重复调用。")
        tk = runtime.get("toolkit")
        if tk is None or not getattr(tk, "tool_groups", None):
            return _text("插件加载器尚未就绪，请稍后重试。")

        if prepared is not None:
            from core.harness.registry.capability_runtime import validate, validate_activation

            await asyncio.to_thread(validate, prepared, user_id=runtime.get("user_id", prepared.user_id))
            await asyncio.to_thread(
                validate_activation, prepared, target.capability_nodes,
                available_mcp=set(runtime.get("prepared_servers") or {}),
            )

        new_tool_names: List[str] = []
        failed_servers: List[str] = []
        skill_lines: List[str] = []

        async with _activation_stage(tk, runtime, prepared) as stage:
            mcp_ids = [m for m in [*target.mcp_ids, *target.bound_mcp_ids] if m not in stage.connected]
            if mcp_ids:
                from core.capabilities.mcp.service import McpServerConfigService
                from core.harness.registry.local_publication import ensure_native_servers
                from core.llm.factory.tools.mcp_config import inject_runtime_headers as _inject_runtime_headers
                from core.llm.mcp.callbacks import Interactions
                from core.llm.mcp.lifetime import discover

                if prepared is not None:
                    cfgs = runtime["prepared_servers"]
                else:
                    svc = McpServerConfigService.get_instance()
                    cfgs = dict(svc.get_all_servers(enabled_only=True))
                    try:
                        cfgs.update(svc.get_owned_servers(str(runtime.get("user_id") or ""), enabled_only=False))
                    except Exception as fallback_error:  # noqa: BLE001
                        from core.infra.failures import record_best_effort_failure

                        record_best_effort_failure("core.llm.tools.plugin_activation:load_plugin", fallback_error)
                wanted_cfgs = _inject_runtime_headers(
                    {k: v for k, v in cfgs.items() if k in set(mcp_ids)},
                    current_user_id=runtime.get("user_id"),
                    chat_id=runtime.get("chat_id"),
                    enabled_kb_ids=runtime.get("enabled_kb_ids"),
                    channel_origin=runtime.get("channel_origin"),
                    reranker_enabled=bool(runtime.get("reranker_enabled")),
                )

                request = runtime.get("request")
                scope = (
                    (request.current_user_id, request.chat_id, request.capability_scope)
                    if request is not None and request.current_user_id and request.chat_id and not request.isolated
                    else None
                )
                for key, cfg in wanted_cfgs.items():
                    client = None
                    try:
                        await stage.checkpoint()
                        await ensure_native_servers({key: cfg})
                        interactions = (
                            Interactions(request, key, bool(runtime.get("approval_available")), agent=runtime.get("agent"))
                            if request is not None else None
                        )
                        client = await discover(
                            key, {**cfg, "read_only": bool(runtime.get("read_only"))},
                            interactions=interactions, scope=scope,
                        )
                        tools = client.tools
                        await stage.checkpoint()
                    except BaseException as exc:  # noqa: BLE001
                        if client is not None:
                            from core.llm.mcp.manager import close_clients

                            await close_clients([client])
                        if isinstance(exc, asyncio.CancelledError):
                            raise
                        logger.warning("[plugin-loader] MCP '%s' connect failed: %s", key, exc)
                        failed_servers.append(key)
                        continue
                    stage.add_client(key, client)
                    new_tool_names.extend(t.name for t in tools if getattr(t, "name", None))
                for key in mcp_ids:
                    if key not in wanted_cfgs and key not in failed_servers:
                        failed_servers.append(key)

            await stage.checkpoint()
            if failed_servers:
                raise RuntimeError("插件 MCP 服务不可用：" + "、".join(failed_servers))

            if (loader := runtime.get("loader")) is not None and target.skill_ids:
                def _resolve_skills():
                    try:
                        found = loader.load_all_metadata() or {}
                    except Exception:  # noqa: BLE001
                        found = {}
                    from core.capabilities.skills.store.index import lists_from_metadata, runtime_loaders

                    if prepared is None and lists_from_metadata(loader):
                        return found, {l.runtime_name: (l, l.directory) for l in runtime_loaders(loader, target.skill_ids)}
                    from core.capabilities.skills.runtime_loader import RuntimeNamedSkillLoader

                    built = {}
                    for sid in target.skill_ids:
                        try:
                            d = loader.get_skill_dir(sid)
                        except Exception:  # noqa: BLE001
                            d = None
                        if d:
                            built[sid] = (RuntimeNamedSkillLoader(d, sid, prepared), d)
                    return found, built

                meta, built = await asyncio.to_thread(_resolve_skills)
                from core.capabilities.skills.config import model_facing_skill_dir

                for sid in target.skill_ids:
                    if sid not in built:
                        continue
                    skill_loader, d = built[sid]
                    stage.group.skills_or_loaders.append(skill_loader)
                    stage.skill_dirs.append(d)
                    item = meta.get(sid)
                    skill_lines.append(f"- `{sid}`：`{model_facing_skill_dir(sid, d)}/SKILL.md` — {getattr(item, 'description', '') or ''}")
                    try:
                        from core.ontology.runtime_pack import register_runtime_asset_tags

                        register_runtime_asset_tags(
                            runtime.get("ontology_runtime") or {}, kind="skill", asset_id=sid,
                            tags=list(getattr(item, "tags", []) or []),
                        )
                    except Exception as fallback_error:  # noqa: BLE001
                        from core.infra.failures import record_best_effort_failure

                        record_best_effort_failure("core.llm.tools.plugin_activation:load_plugin", fallback_error)

            await stage.checkpoint()

        if (pc := runtime.get("permission_context")) is not None and new_tool_names:
            try:
                from agentscope.permission import PermissionBehavior, PermissionRule

                for n in new_tool_names:
                    pc.allow_rules.setdefault(n, []).append(
                        PermissionRule(tool_name=n, rule_content="", behavior=PermissionBehavior.ALLOW, source="jx_trusted")
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning("[plugin-loader] allow_rules append failed: %s", exc)

        activated.add(target.slug)
        if runtime.get("persist", True):
            await asyncio.to_thread(plugin_activation_history.record_plugin_activation, runtime.get("chat_id"), [target.install_id])

        parts = [f"插件「{target.name}」已加载。"]
        if new_tool_names:
            parts.append("新增工具（下一步即可直接调用）：" + "、".join(f"`{n}`" for n in new_tool_names))
        if skill_lines:
            parts.append("新增技能（使用前必须先用 `view_text_file` 读取所列说明文件）：\n" + "\n".join(skill_lines))
        if failed_servers:
            parts.append("以下 MCP 服务连接失败，其工具本轮不可用：" + "、".join(failed_servers))
        if not new_tool_names and not skill_lines:
            parts.append("该插件本轮没有可加载的组件（可能均已被禁用）。")
        return _text("\n".join(parts))

    toolkit.append(function_tool(load_plugin))
