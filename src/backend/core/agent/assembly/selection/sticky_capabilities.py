"""Assembly stage: add what the user picked for this turn and activated earlier in the chat."""

from __future__ import annotations

import asyncio
from typing import Any

from core.agent.assembly.capability_selection import (
    CapabilitySelection,
    RequiredCapabilities,
    StickyCapabilities,
    merged,
)
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope, logger
from core.agent.assembly.selection import capabilities, session_capabilities
from core.agent.assembly.turn_inputs import TurnInputs
from core.capabilities.plugins import progressive_loading as plugin_runtime
from core.foundation.harness import registry
from core.foundation.harness.registry import run_capabilities
from core.foundation.harness.registry.run_capabilities import has_run_capabilities


async def sticky_capabilities(
    request: AgentRequest, inputs: TurnInputs, scope: AssemblyScope, selection: CapabilitySelection
) -> None:
    """Enable what the user picked for this turn and what the chat activated before.

    Reads ``scope.required`` and the chat's saved activations (``inputs``). Writes
    ``selection.sticky``; adds to the request's skills and servers.
    """
    inherited_skills = set(request.enabled_skill_ids or [])
    inherited_mcps = set(request.enabled_mcp_ids or [])
    if (
        has_run_capabilities()
        and not request.disable_tools
        and not request.turbo_mode
        and request.user_agent is None
        and request.enabled_skill_ids is None
    ):
        request.enabled_skill_ids = await asyncio.to_thread(
            lambda: run_capabilities.plugin_skill_defaults(
                request.current_user_id, capabilities.effective_main_available_skills()
            )
        )
    scope.log_step("default capabilities prepared")

    await _enable_required(request, scope.required)
    chat_id = (
        request.capability_source_chat_id if request.derived_main else None
    ) or request.chat_id
    if (
        not request.disable_tools
        and request.current_user_id
        and chat_id
        # Dedicated profiles own their full binding list. Chat history must not widen it.
        and not (
            request.profile and not registry.agent_profile(request.profile).inherit_default_mcps
        )
        and scope.evaluation is None
        and (not request.turbo_mode or selection.mode.manual_invoke)
    ):
        try:
            await _restore(request, inputs, scope, selection, chat_id)
        except Exception as exc:  # noqa: BLE001
            if has_run_capabilities():
                raise  # a saved source must not silently disappear or change account
            logger.warning("[factory] sticky capability restore failed: %s", exc)

    if request.derived_main:
        # A fork rechecks parent activation authority but never gains later grants.
        selection.sticky.keep(skill_ids=inherited_skills, mcp_ids=inherited_mcps)
        request.enabled_skill_ids = [
            s for s in request.enabled_skill_ids or [] if s in inherited_skills
        ]
        request.enabled_mcp_ids = [m for m in request.enabled_mcp_ids or [] if m in inherited_mcps]


async def _enable_required(request: AgentRequest, required: RequiredCapabilities) -> None:
    # A plugin explicitly selected for this turn is stronger than the default
    # catalog, a dedicated agent's saved bindings, and a restricted mode's
    # ordinary capability set. The API already enforced installation, ownership,
    # and dependency readiness; merge only those components so the execution guard
    # below has a real surface to require.
    if required.plugin_id:
        await capabilities.enable_skills(request, required.plugin_skill_ids)
        await capabilities.enable_mcps(request, required.plugin_mcp_ids)
    if required.skill_id:
        await capabilities.enable_skills(request, [required.skill_id])
    # A direct connector selection is a stronger per-turn user instruction
    # than the normal catalog/profile assembly. Keep the ordinary defaults and
    # add the selected connector; ownership/enabled-server filtering in the
    # server stage is still the final security boundary.
    if required.connector_ids:
        await capabilities.enable_mcps(request, required.connector_ids)


async def _restore(
    request: AgentRequest,
    inputs: TurnInputs,
    scope: AssemblyScope,
    selection: CapabilitySelection,
    chat_id: str,
) -> None:
    """Bring back the capabilities activated in ``chat_id`` and enable them.

    Successful explicit activation is a chat-level capability grant, not a
    one-request hint. Restore plugins, direct skills and direct connectors
    before progressive deferral and profile narrowing so later turns keep
    exactly the same surface even while personal catalog switches remain off.
    Both resolvers recheck visibility, admin state and dependencies each turn.
    """
    user_id = str(request.current_user_id)

    async def once(kind: str, resolve, **sources: Any) -> Any:
        # Resolved once per turn: a rebuild for another mode reuses it.
        return await asyncio.to_thread(
            inputs.once,
            (kind, user_id, chat_id),
            lambda: resolve(
                user_id=user_id,
                chat_id=chat_id,
                load_extra_data=lambda: inputs.chat_extra_data(chat_id),
                **sources,
            ),
        )

    plugins, direct = await asyncio.gather(
        once(
            "sticky_plugins",
            plugin_runtime.resolve_sticky_plugin_capabilities,
            load_installations=lambda: inputs.visible_plugins(user_id),
        ),
        once("sticky_direct", session_capabilities.resolve_session_activated_capabilities),
    )
    for unavailable in plugins.unavailable_ids:
        scope.notice(f"此前使用的插件「{unavailable}」已停用或暂不可用。")
    sticky = selection.sticky = StickyCapabilities(
        plugin_ids=list(plugins.install_ids),
        plugin_skill_ids=list(plugins.skill_ids),
        plugin_mcp_ids=list(plugins.mcp_ids),
        direct_skill_ids=list(direct.skill_ids),
        direct_mcp_ids=list(direct.mcp_ids),
    )
    skill_ids = merged(sticky.plugin_skill_ids, sticky.direct_skill_ids)
    mcp_ids = merged(sticky.plugin_mcp_ids, sticky.direct_mcp_ids)
    if skill_ids:
        await capabilities.enable_skills(request, skill_ids)
    if mcp_ids:
        await capabilities.enable_mcps(request, mcp_ids)
    if sticky.plugin_ids or skill_ids or mcp_ids:
        logger.info(
            "[factory] sticky capabilities restored chat=%s installs=%s skills=%d mcp=%d",
            request.chat_id,
            sticky.plugin_ids,
            len(skill_ids),
            len(mcp_ids),
        )
