"""Assembly stage: a sub-agent brings its own skills, servers, knowledge bases and plugins."""

from __future__ import annotations

import asyncio
from dataclasses import replace

from core.agent.assembly.capability_selection import CapabilitySelection, merged
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope, logger
from core.agent.assembly.selection import capabilities
from core.capabilities.plugins import progressive_loading as plugin_runtime
from core.foundation.db.threads import run_db
from core.foundation.harness.registry.run_capabilities import has_run_capabilities


async def subagent_bindings(
    request: AgentRequest, scope: AssemblyScope, selection: CapabilitySelection
) -> None:
    """Replace the request's enabled lists by those of the sub-agent's definition.

    Reads ``request.user_agent``; does nothing without one. Writes the three enabled lists
    and, for bound plugins the sub-agent loads on demand, ``selection.plugins``.
    """
    if request.user_agent is None:
        return
    request.enabled_mcp_ids = list(request.user_agent.mcp_server_ids or [])
    # On a desktop this may download the account's cloud skills first.
    request.enabled_skill_ids = await asyncio.to_thread(
        capabilities.device_available_skill_ids,
        list(request.user_agent.skill_ids or []),
        plugin_ids=list(request.user_agent.plugin_ids or []),
        user_id=request.current_user_id,
    )
    # Keep the definition the capability runtime inspects in sync with the
    # device-available set: preflight re-derives dependencies from the agent
    # definition, so a bound-but-unavailable skill must be dropped here too,
    # otherwise it re-raises DependencyMissing for a skill this device lacks.
    if list(request.user_agent.skill_ids or []) != request.enabled_skill_ids:
        request.user_agent = replace(request.user_agent, skill_ids=list(request.enabled_skill_ids))
    request.enabled_kb_ids = request.user_agent.kb_ids or []

    plugin_ids = request.user_agent.plugin_ids or []
    if not plugin_ids:
        return
    if (
        not request.disable_tools
        and not has_run_capabilities()
        and scope.api is None
        and plugin_runtime.progressive_plugin_loading_enabled()
    ):
        selection.plugins = await _deferred_plugins(request, plugin_ids)
    # Merge the bound plugins' component skills + MCPs into the loose bindings.
    skill_ids, mcp_ids = await run_db(
        capabilities.expand_plugin_bindings, plugin_ids, user_id=request.current_user_id
    )
    if (deferred := selection.plugins) is not None:
        # Deferred components stay out of the assembly; stdio-transport
        # plugins (absent from deferred_*) still expand eagerly.
        skill_ids = [s for s in skill_ids if s not in deferred.deferred_skill_ids]
        mcp_ids = [m for m in mcp_ids if m not in deferred.deferred_mcp_ids]
    request.enabled_skill_ids = merged(request.enabled_skill_ids, skill_ids)
    request.enabled_mcp_ids = merged(request.enabled_mcp_ids, mcp_ids)


async def _deferred_plugins(request: AgentRequest, plugin_ids: list):
    """The bound plugins the sub-agent loads on demand, or None to load them all now.

    Activation is in-run only (no sticky persistence: sub-agent runs are
    short-lived and isolated, and writing under the parent chat's key would leak
    the activation into the main agent's assembly).
    """

    def resolve():
        # Same ownership/release narrowing the eager expansion
        # would have received via filter_skill_ids_for_user.
        return plugin_runtime.resolve_bound_progressive_plugins(
            list(plugin_ids),
            skill_filter=lambda ids: capabilities.filter_skill_ids_for_user(
                ids, request.current_user_id
            ),
        )

    try:
        resolution = await asyncio.to_thread(resolve)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[factory] subagent progressive plugin resolve failed（回退全量装配）: %s", exc
        )
        return None
    return resolution if resolution.directory else None
