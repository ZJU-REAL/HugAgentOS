"""Freeze the capabilities of one agent run on this device."""

from __future__ import annotations

import asyncio
from typing import Optional

from core.capabilities.plugins.progressive_loading.models import ProgressiveResolution, progressive_plugin_loading_enabled
from core.capabilities.skills.loading import loader_factory
from core.foundation.harness.capability_errors import CapabilityError
from core.agent.assembly.capability_selection import CapabilitySelection, DeviceCapabilities, merged
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope
from core.agent.assembly.selection import capabilities as factory_capabilities
from features.desktop.capabilities.paths import capabilities_enabled



def _selected_skills(request: AgentRequest) -> list[str]:
    if request.enabled_skill_ids is not None:
        return request.enabled_skill_ids
    return factory_capabilities.effective_main_available_skills()


async def device_preparation(
    request: AgentRequest, scope: AssemblyScope, selection: CapabilitySelection
) -> DeviceCapabilities:
    from features.desktop.capabilities import runtime as capability_runtime

    environment = request.project_environment
    mode_plugin_ids = [
        p for p in selection.mode.plugin_ids if environment is None or p in environment.plugin_ids
    ]
    plugins = None
    if capabilities_enabled() and not request.disable_tools and scope.for_account:
        plugins = await _resolve_plugins(request, scope, selection, mode_plugin_ids)
    scope.log_step("progressive definitions resolved")
    if not capabilities_enabled() or request.disable_tools:
        return DeviceCapabilities(plugins=plugins)

    loader = loader_factory.get_skill_loader()
    skill_ids = _selected_skills(request)

    def materialize():
        for skill_id in skill_ids or []:
            try:
                loader.get_skill_dir(skill_id)
            except (CapabilityError, OSError, ValueError):
                scope.notice(f"技能「{skill_id}」的本机文件暂不可用。")

    await asyncio.to_thread(materialize)
    scope.log_step("selected skill files ready")
    required = scope.required
    plugin_ids = merged(
        getattr(request.user_agent, "plugin_ids", None) or [],
        selection.sticky.plugin_ids,
        mode_plugin_ids,
        [required.plugin_id] if required.plugin_id else [],
    )
    if environment is not None:
        plugin_ids = [p for p in plugin_ids if p in environment.plugin_ids]
    prepared = await asyncio.to_thread(
        capability_runtime.prepare,
        scope.capability_run_key,
        str(request.current_user_id or ""),
        skill_ids=skill_ids,
        scope_id=request.capability_scope,
        agent_definition=request.user_agent,
        plugin_ids=plugin_ids,
        explicit_skill_ids=[s for s in [required.skill_id, *required.plugin_skill_ids] if s],
    )
    return DeviceCapabilities(skill_ids=skill_ids, plugins=plugins, prepared=prepared)


async def _resolve_plugins(
    request: AgentRequest,
    scope: AssemblyScope,
    selection: CapabilitySelection,
    mode_plugin_ids: list[str],
) -> Optional[ProgressiveResolution]:
    """The installed plugins the run loads on demand; None loads them all now."""
    from features.desktop import plugin_resolution

    required, sticky = scope.required, selection.sticky
    resolution = await asyncio.to_thread(
        plugin_resolution.resolve_desktop_progressive_plugins,
        user_id=str(request.current_user_id or ""),
        enabled_skill_ids=_selected_skills(request),
        enabled_mcp_ids=[
            key
            for key in selection.servers.keys
            if request.enabled_mcp_ids is None or key in request.enabled_mcp_ids
        ],
        plugin_ids=list(request.user_agent.plugin_ids or []) if request.user_agent else None,
        activated_ids=[*sticky.plugin_ids, *mode_plugin_ids, required.plugin_id],
        invoked_skill_ids=[
            *(request.invoked_skill_ids or []),
            *sticky.direct_skill_ids,
            required.skill_id,
        ],
        invoked_mcp_ids=[
            *(request.invoked_mcp_ids or []),
            *sticky.direct_mcp_ids,
            *required.connector_ids,
        ],
    )
    if resolution.unavailable_skill_ids:
        request.enabled_skill_ids = [
            sid for sid in _selected_skills(request) if sid not in resolution.unavailable_skill_ids
        ]
    if (
        not resolution.directory
        or request.turbo_mode
        or not progressive_plugin_loading_enabled()
    ):
        return None
    return resolution
