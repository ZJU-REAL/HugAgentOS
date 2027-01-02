"""Assembly stage: apply the orchestration profile that governs this kind of task."""

from __future__ import annotations

import asyncio
from typing import Any

from core.agent.assembly.capability_selection import CapabilitySelection, merged
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope, logger
from core.agent.assembly.selection import capabilities
from core.agent.assembly.turn_inputs import TurnInputs


async def profile_selection(
    request: AgentRequest, inputs: TurnInputs, scope: AssemblyScope, selection: CapabilitySelection
) -> None:
    """Pick the profile, then let it narrow what the agent is offered.

    Reads the picked and restored capabilities, which a profile may not hide. Writes
    ``selection.profile`` and ``skill_evidence``; narrows ``selection.bound_skill_ids`` and the
    request's skills, servers and sub-agents.
    """
    if request.user_agent is None and not request.profile:
        # A user-built sub-agent carries its own explicit bindings. Applying a
        # learned profile on top would override a person's deliberate
        # configuration with a statistical one, which is not a trade the person
        # agreed to. A module's dedicated agent profile is configured the same way.
        try:
            # The turn resolved it already when it sized memory retrieval.
            selection.profile = await asyncio.to_thread(
                inputs.orchestration_profile,
                str(request.chat_mode or "chat"),
                request.current_user_id or "",
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[factory] profile load failed, using built-in: %s", exc)
    _narrow_skills(request, scope, selection)
    selection.skill_evidence = _available_skills(selection.bound_skill_ids)
    _narrow_subagents(request, selection)
    await _narrow_servers(request, scope, selection)


def _narrow_skills(
    request: AgentRequest, scope: AssemblyScope, selection: CapabilitySelection
) -> None:
    """Offer only the profile's skills, plus those the user asked for.

    Anything outside the profile is not a candidate, which is the mechanism that
    stops a skill distilled from one family from being in view during another —
    the leak that text annotations were measured to be unable to close.
    """
    profile = selection.profile
    if not profile.skill_ids:
        return
    allowed = set(profile.skill_ids)
    # A learned/default orchestration profile may narrow ambient skills,
    # but it must not erase chat-sticky or currently explicit capabilities.
    kept = [
        *selection.sticky.plugin_skill_ids,
        *selection.sticky.direct_skill_ids,
        *scope.required.plugin_skill_ids,
        *([scope.required.skill_id] if scope.required.skill_id else []),
    ]
    ambient = [sid for sid in selection.bound_skill_ids if sid in allowed]
    selection.bound_skill_ids = merged(ambient or profile.skill_ids, kept)
    if request.enabled_skill_ids is not None:
        enabled = [sid for sid in request.enabled_skill_ids if sid in allowed]
        request.enabled_skill_ids = merged(enabled, kept)


def _available_skills(skill_ids: list[str]) -> dict[str, Any]:
    """Skill availability evidence (GCE ticket 10): which skills the model could use this turn.

    Skill *loading* keeps its own logic — every enabled skill's name and description
    goes into the prompt and the model opens what it wants — so this records
    availability, not a ranked choice, and ``degraded`` says so.

    Whether a skill was actually *used* is a separate observation
    (``skill.opened``), recorded from the tool log. Keeping the two apart is
    what the decremental engine needs; narrowing what gets loaded is not.
    """
    available = merged(skill_ids)
    return {
        "strategy": "passthrough",
        "degraded": True,
        "degrade_reason": "top_k_disabled",
        "selected": available,
        "candidates": [
            {"skill_id": skill_id, "score": None, "selected": True, "reason": "", "rank": rank}
            for rank, skill_id in enumerate(available, start=1)
        ],
        "rejected": [],
    }


def _narrow_subagents(request: AgentRequest, selection: CapabilitySelection) -> None:
    """Keep the sub-agents the profile routes this task type to.

    A route says "for this task type, this work goes to a separate context";
    anything the profile does not route to stays out of view for this task type,
    which is the same narrowing argument as the tool allowlist — an unroutable
    sub-agent in the prompt is a delegation the model can attempt and should not.

    Evolution-authored agents ship disabled until their route is approved as a
    prompt change, so this never surfaces one the reviewer has not seen.
    """
    routes = selection.profile.subagent_routes
    if routes and request.visible_subagents:
        task_type = str(request.chat_mode or "chat")
        routed = {
            route.agent_id
            for route in routes
            if not route.task_types or task_type in route.task_types
        }
        request.visible_subagents = [
            agent
            for agent in request.visible_subagents
            if str(agent.get("agent_id") or "") in routed
        ]


async def _narrow_servers(
    request: AgentRequest, scope: AssemblyScope, selection: CapabilitySelection
) -> None:
    """Apply the profile's tool allowlist.

    It can only narrow: the candidate that produced it was validated against the
    base grant, and intersecting here means even a stored profile that has
    outlived a narrowed grant cannot re-widen it.
    """
    profile = selection.profile
    # Turbo's retrieval trio is a product contract, not a learned assembly —
    # a stored profile allowlist must not re-narrow it (it would silently drop
    # KB / web_fetch and leave quick lookup search-only).
    if profile.tool_allowlist is None or request.turbo_mode:
        return
    allowed = set(profile.tool_allowlist)
    current = await capabilities.mcp_ids_or_defaults(request)
    # A user-selected connector must not disappear silently behind a learned
    # profile. It remains subject to the real server/ownership gate below.
    request.enabled_mcp_ids = merged(
        (mcp_id for mcp_id in current if mcp_id in allowed),
        selection.sticky.plugin_mcp_ids,
        selection.sticky.direct_mcp_ids,
        scope.required.connector_ids,
        scope.required.plugin_mcp_ids,
    )
    logger.info(
        "[factory] profile %s narrowed MCP servers %d → %d",
        profile.profile_id,
        len(current),
        len(request.enabled_mcp_ids),
    )
