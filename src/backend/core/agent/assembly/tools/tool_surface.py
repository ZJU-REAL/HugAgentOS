"""Assembly stage: compute the tool schemas and check what the user picked is really there."""

from __future__ import annotations

import asyncio
from typing import Any

from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope
from core.agent.assembly.selection import session_capabilities
from core.agent.assembly.tools.assembled import AssembledTools
from core.capabilities.plugins import progressive_loading as plugin_runtime
from core.ontology.enforcement.runtime_pack import register_runtime_asset_tags


async def tool_surface(
    request: AgentRequest, scope: AssemblyScope, prepared: Any, tools: AssembledTools
) -> None:
    """Compute what the model will see, before the tools the prompt stage adds.

    Reads everything registered so far and the active ontology. Writes ``tools.schemas``,
    ``ontology_runtime`` and ``hidden_tool_names``; keeps the user's working picks for the
    chat and reports the others as notices.
    """
    scope.log_step("tools registered")
    await _tag_ontology_assets(request, scope, tools)
    # Compute schemas first in the "subagent tools not yet registered" state
    # (consistent with 1.x: subagent tools are registered after
    # get_json_schemas, so they don't enter the system_prompt's tool list).
    # Skill's built-in viewer is hidden unconditionally. This preliminary
    # tool-only surface does not need to enumerate every skill; the final
    # toolkit still loads/validates the complete visible skill instructions.
    preliminary = tools.build_toolkit(request, scope, prepared, include_skills=False)
    tools.schemas = await preliminary.get_tool_schemas()
    await _settle_required(request, scope, tools)
    scope.log_step("tool schemas computed (%d)", len(tools.schemas or []))


async def _tag_ontology_assets(
    request: AgentRequest, scope: AssemblyScope, tools: AssembledTools
) -> None:
    """Tell the ontology runtime which skills and sub-agents exist, and hide what it forbids."""
    if isinstance(request.ontology_runtime, dict):
        tools.ontology_runtime = request.ontology_runtime
    runtime = tools.ontology_runtime
    # Cached, but rescanned after any skill change: never on the event loop.
    metadata = await asyncio.to_thread(tools.loader.load_all_metadata)
    scope.log_step("skill metadata loaded (%d)", len(metadata or {}))
    for skill_id in tools.skill_ids:
        tags = list(getattr(metadata.get(skill_id), "tags", []) or [])
        register_runtime_asset_tags(runtime, kind="skill", asset_id=skill_id, tags=tags)
    for agent in request.visible_subagents or []:
        extra = agent.get("extra_config") or {}
        register_runtime_asset_tags(
            runtime,
            kind="subagent",
            asset_id=str(agent.get("agent_id") or ""),
            tags=[*(agent.get("ontology_tags") or []), *(extra.get("ontology_tags") or [])],
        )
    tools.hidden_tool_names = {
        tool_name
        for pack in runtime.get("packs", [])
        for workflow in pack.get("workflows", [])
        for tool_name in workflow.get("forbidden_tools", [])
    }


async def _settle_required(
    request: AgentRequest, scope: AssemblyScope, tools: AssembledTools
) -> None:
    """Report picked capabilities that did not make it, and keep the others for the chat."""
    required = scope.required
    visible = {
        str(schema.get("function", {}).get("name") or "")
        for schema in tools.schemas
        if isinstance(schema, dict)
    }
    # A skill is registered exactly when skill_registration resolved its directory
    # and gave it a loader; asking the loader again would re-read the database.
    registered = {
        getattr(skill_loader, "runtime_name", None) for skill_loader in tools.native.skill_loaders
    }

    def readable(skill_id: str) -> bool:
        return (
            skill_id in tools.skill_ids and skill_id in registered and "view_text_file" in visible
        )

    connector_usable = any(name in visible for name in tools.connector_tool_names)
    if tools.connector_tool_names and not connector_usable:
        scope.notice("所选连接器当前没有可调用工具。")
    skill_usable = bool(required.skill_id and readable(required.skill_id))
    if required.skill_id and not skill_usable:
        scope.notice(f"所选技能「{required.skill_name}」的说明文件暂不可用。")
    plugin_usable = any(name in visible for name in tools.plugin_tool_names) or any(
        readable(skill_id) for skill_id in required.plugin_skill_ids
    )
    if required.plugin_id and not plugin_usable:
        scope.notice(f"所选插件「{required.plugin_name}」当前没有可执行能力。")

    if not request.chat_id:
        return
    if required.plugin_id and plugin_usable:
        # Progressive loading normally persists this during its resolution.
        # Persist here as well so explicit activation is sticky in restricted
        # modes, dedicated-agent chats and when progressive loading is disabled.
        await asyncio.to_thread(
            plugin_runtime.record_plugin_activation,
            request.chat_id,
            [required.plugin_id],
            user_id=str(request.current_user_id or ""),
        )
    if skill_usable or connector_usable:
        await asyncio.to_thread(
            session_capabilities.record_session_capability_activation,
            request.chat_id,
            skill_ids=[required.skill_id] if skill_usable else None,
            mcp_ids=required.connector_ids if connector_usable else None,
        )
