"""Assembly stage: drop what the user may not use, defer plugins, add skill-declared servers."""

from __future__ import annotations

import asyncio

from core.agent.assembly.capability_selection import CapabilitySelection
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope, logger
from core.agent.assembly.selection import capabilities
from core.agent.assembly.turn_inputs import TurnInputs
from core.capabilities.plugins import progressive_loading as plugin_runtime
from core.foundation.db.threads import run_db
from core.foundation.harness import registry
from core.foundation.harness.registry import run_capabilities
from core.foundation.harness.registry.run_capabilities import has_run_capabilities


async def progressive_bindings(
    request: AgentRequest, inputs: TurnInputs, scope: AssemblyScope, selection: CapabilitySelection
) -> None:
    """Drop ids the user may not use, leave plugins for ``load_plugin``, add skills' servers.

    Reads the chat's activated plugins (``inputs``). Writes ``selection.plugins``,
    ``bound_skill_ids`` and ``skill_mcp_ids``; narrows the request's skill, server and
    knowledge base lists.
    """
    if has_run_capabilities() and not request.disable_tools and request.enabled_skill_ids:
        await asyncio.to_thread(
            run_capabilities.ensure_cloud_ready,
            request.current_user_id,
            skill_keys=request.enabled_skill_ids,
        )

    # Security: the request may name other users' private skills and knowledge bases
    # that were never shared with this one.
    async def permitted(filter_ids, ids):
        return await run_db(filter_ids, ids, request.current_user_id) if ids else ids

    request.enabled_skill_ids, request.enabled_kb_ids = await asyncio.gather(
        permitted(capabilities.filter_skill_ids_for_user, request.enabled_skill_ids),
        permitted(capabilities.filter_kb_ids_for_user, request.enabled_kb_ids),
    )

    # Main-path only: a sub-agent's plugin binding is the owner's deliberate
    # configuration (deferred by its own stage) and a restricted mode's plugin set
    # is the admin's deliberate narrowing. So is a module's dedicated agent profile:
    # its explicit lists are its whole surface and its tool filter would hide
    # `load_plugin`, leaving deferred plugins unreachable.
    if (
        not request.disable_tools
        and not request.turbo_mode
        and request.user_agent is None
        and not request.profile
        and request.current_user_id
        and scope.evaluation is None
        and not has_run_capabilities()
        and plugin_runtime.progressive_plugin_loading_enabled()
    ):
        try:
            selection.plugins = await _defer_plugins(request, inputs)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[factory] progressive plugin resolve failed（回退全量装配）: %s", exc)

    await _enable_skill_servers(request, selection)


async def _defer_plugins(request: AgentRequest, inputs: TurnInputs):
    """Progressive plugin loading（渐进式插件加载）.

    Installed plugins' components are removed from this run's enabled sets and
    replaced by a one-line directory entry + a `load_plugin` activation tool (see
    core/capabilities/plugins/progressive_loading/__init__.py). Deferral happens BEFORE the
    skill-bound MCP merge so a deferred skill doesn't pull its bound MCP servers
    into the assembly either. Returns None when there is nothing to list.
    """
    # Normalize the None fallbacks to their concrete resolutions
    # (identical sources to the later phases) so the subtraction
    # below has explicit lists to operate on.
    if request.enabled_skill_ids is None:
        request.enabled_skill_ids = await run_db(
            capabilities.filter_skill_ids_for_user,
            await run_db(capabilities.effective_main_available_skills),
            request.current_user_id,
        )
    request.enabled_mcp_ids = await capabilities.mcp_ids_or_defaults(request)
    user = str(request.current_user_id)
    chat = (request.capability_source_chat_id if request.derived_main else None) or request.chat_id
    # The chat row and the visible installations are the reads the
    # sticky restore of this turn already made.
    resolution = await asyncio.to_thread(
        plugin_runtime.resolve_progressive_plugins,
        user_id=user,
        chat_id=chat,
        enabled_skill_ids=request.enabled_skill_ids,
        enabled_mcp_ids=request.enabled_mcp_ids,
        invoked_skill_ids=request.invoked_skill_ids,
        invoked_mcp_ids=request.invoked_mcp_ids,
        load_extra_data=(lambda: inputs.chat_extra_data(chat)) if chat else None,
        load_installations=lambda: inputs.visible_plugins(user),
    )
    if resolution.deferred_skill_ids:
        request.enabled_skill_ids = [
            s for s in request.enabled_skill_ids if s not in resolution.deferred_skill_ids
        ]
    if resolution.deferred_mcp_ids:
        request.enabled_mcp_ids = [
            m for m in request.enabled_mcp_ids if m not in resolution.deferred_mcp_ids
        ]
    return resolution if resolution.directory else None


async def _enable_skill_servers(request: AgentRequest, selection: CapabilitySelection) -> None:
    """Add the MCP servers the enabled skills declare.

    A skill's MCP binding is an explicit capability grant, just like a sub-agent binding.
    Merge only the MCPs declared by enabled skills; unrelated disabled MCPs remain disabled.
    """
    selection.bound_skill_ids = await capabilities.skill_ids_or_defaults(request)
    if request.disable_tools:
        return
    # Skill metadata is rescanned after any skill change, so read it off the loop.
    mcp_ids = await run_db(capabilities.mcp_ids_bound_to_skills, selection.bound_skill_ids)
    if request.profile and not registry.agent_profile(request.profile).inherit_default_mcps:
        mcp_ids = [m for m in mcp_ids if m in (request.enabled_mcp_ids or [])]
    selection.skill_mcp_ids = mcp_ids
    if mcp_ids:
        await capabilities.enable_mcps(request, mcp_ids)
