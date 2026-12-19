"""Agent assembly phase: progressive bindings. """

from __future__ import annotations

import asyncio

from core.harness.registry.run_capabilities import has_run_capabilities
from core.llm.factory.request import AgentRequest
from core.llm.factory.selection import capabilities as factory_capabilities
from core.llm.factory.turn_inputs import TurnInputs
from core.db.threads import run_db


async def progressive_bindings(request: AgentRequest, inputs: TurnInputs, *, _eval_scope, _log):
    if has_run_capabilities() and not request.disable_tools and request.enabled_skill_ids:
        from core.harness.registry.run_capabilities import ensure_cloud_ready

        await asyncio.to_thread(
            ensure_cloud_ready, request.current_user_id, skill_keys=request.enabled_skill_ids
        )

    # Security: strip out other users' private skills, preventing unauthorized skill_ids passed in from the frontend
    if request.enabled_skill_ids:
        request.enabled_skill_ids = await run_db(factory_capabilities.filter_skill_ids_for_user,
            request.enabled_skill_ids, request.current_user_id
        )

    # ── Progressive plugin loading（渐进式插件加载）────────────────────────
    # Main-path only: a sub-agent's plugin binding is the owner's deliberate
    # configuration and a restricted mode's plugin set is the admin's deliberate
    # narrowing — both stay eager. So does a module's dedicated agent profile:
    # its explicit lists are its whole surface and its tool filter would hide
    # `load_plugin`, leaving deferred plugins unreachable. Here, installed plugins' components are
    # removed from this run's enabled sets and replaced by a one-line directory
    # entry + a `load_plugin` activation tool (see core/capabilities/plugins/runtime/__init__.py).
    # Deferral happens BEFORE the skill-bound-MCP merge below so a deferred
    # skill doesn't pull its bound MCP servers into the assembly either.
    _progressive = None
    if (
        not request.disable_tools
        and not request.turbo_mode
        and request.user_agent is None
        and not request.profile
        and request.current_user_id
        and _eval_scope is None
    ):
        from core.capabilities.plugins import runtime as _plug

        if not has_run_capabilities() and _plug.progressive_plugin_loading_enabled():
            try:
                # Normalize the None fallbacks to their concrete resolutions
                # (identical sources to the later phases) so the subtraction
                # below has explicit lists to operate on.
                if request.enabled_skill_ids is None:
                    request.enabled_skill_ids = await run_db(factory_capabilities.filter_skill_ids_for_user,
                        await run_db(factory_capabilities.effective_main_available_skills),
                        request.current_user_id,
                    )
                request.enabled_mcp_ids = await factory_capabilities.mcp_ids_or_defaults(request)
                user = str(request.current_user_id)
                chat = (request.capability_source_chat_id if request.derived_main else None) or request.chat_id
                # The chat row and the visible installations are the reads the
                # sticky restore of this turn already made.
                _progressive = await asyncio.to_thread(
                    _plug.resolve_progressive_plugins,
                    user_id=user,
                    chat_id=chat,
                    enabled_skill_ids=request.enabled_skill_ids,
                    enabled_mcp_ids=request.enabled_mcp_ids,
                    invoked_skill_ids=request.invoked_skill_ids,
                    invoked_mcp_ids=request.invoked_mcp_ids,
                    load_extra_data=(lambda: inputs.chat_extra_data(chat)) if chat else None,
                    load_installations=lambda: inputs.visible_plugins(user),
                )
                if _progressive.deferred_skill_ids:
                    request.enabled_skill_ids = [
                        s
                        for s in request.enabled_skill_ids
                        if s not in _progressive.deferred_skill_ids
                    ]
                if _progressive.deferred_mcp_ids:
                    request.enabled_mcp_ids = [
                        m for m in request.enabled_mcp_ids if m not in _progressive.deferred_mcp_ids
                    ]
                if not _progressive.directory:
                    _progressive = None
            except Exception as exc:  # noqa: BLE001
                _log.warning(
                    "[factory] progressive plugin resolve failed（回退全量装配）: %s",
                    exc,
                )
                _progressive = None

    # A skill's MCP binding is an explicit capability grant, just like a sub-agent binding.
    # Merge only the MCPs declared by enabled skills; unrelated disabled MCPs remain disabled.
    skill_ids_for_bindings = await factory_capabilities.skill_ids_or_defaults(request)
    # Skill metadata is rescanned after any skill change, so read it off the loop.
    skill_bound_mcp_ids = (
        await run_db(factory_capabilities._mcp_ids_bound_to_skills, skill_ids_for_bindings)
        if not request.disable_tools
        else []
    )
    if request.profile:
        from core.harness.registry import agent_profile
        if not agent_profile(request.profile).inherit_default_mcps:
            skill_bound_mcp_ids = [m for m in skill_bound_mcp_ids if m in (request.enabled_mcp_ids or [])]
    if skill_bound_mcp_ids:
        base_mcp_ids = await factory_capabilities.mcp_ids_or_defaults(request)
        request.enabled_mcp_ids = list(dict.fromkeys([*base_mcp_ids, *skill_bound_mcp_ids]))

    # Security: strip out KBs the current user has no access to (public-KB
    # permission assignment) — the frontend-supplied enabled_kb_ids may include
    # unauthorized scoped KBs; filter by the user's visible set here so the
    # agent only retrieves from authorized KBs.
    if request.enabled_kb_ids:
        request.enabled_kb_ids = await run_db(factory_capabilities._filter_kb_ids_for_user,
            request.enabled_kb_ids, request.current_user_id
        )

    # ── Orchestration profile (the assembly this task type calls for) ───────
    # Resolved per run, per subject. This is the only place the profile is read,
    # so everything it governs — which tools are visible, which skills are
    # offered, what the retrieval budget is — is decided once, here, from one
    # reviewed artefact rather than from constants scattered across the module.

    return (
        _progressive,
        skill_bound_mcp_ids,
        skill_ids_for_bindings,
    )
