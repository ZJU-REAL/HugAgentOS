"""Assembly stage: settle who the run acts for and confine the request to it."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, Optional

from core.agent.api_access.project import bind_project_api_runtime
from core.agent.api_access.scope import AgentApiExecutionScope, parse_api_scope
from core.agent.assembly.capability_selection import RequiredCapabilities, clean_ids
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope
from core.agent.assembly.turn_inputs import TurnInputs
from core.capabilities.agents.builtin import get_builtin_subagent
from core.foundation.db.threads import run_db
from core.foundation.harness.registry import capability_runtime, run_capabilities
from core.foundation.harness.registry.evaluation import (
    evaluation_user_agent,
    parse_evaluation_scope,
)
from core.foundation.harness.tool_call_context import CURRENT_RUN_BINDING
from core.models import config as model_config
from core.workspace.sandbox.permissions.approval import normalize_approval_mode
from core.workspace.sandbox.permissions.authority import resolve_run_authority


def _confine_to_evaluation(request: AgentRequest, evaluation: Any) -> None:
    """A benchmark attempt sees its leased sandbox and the built-in agents, nothing of the account."""
    if request.agent_api_scope:
        raise ValueError("Evaluation cannot inherit an agent API execution scope")
    request.memory_enabled = False
    request.project_ctx = request.channel_origin = request.mode_spec = None
    request.top_level_chat = request.workflow_mode = request.plan_mode = request.turbo_mode = False
    request.enabled_mcp_ids, request.enabled_skill_ids, request.enabled_kb_ids = [], [], []
    request.invoked_skill_ids, request.invoked_mcp_ids, request.required_mcp_ids = [], [], []
    request.required_skill_id = request.required_skill_name = None
    request.required_plugin_id = request.required_plugin_name = None
    request.required_plugin_skill_ids, request.required_plugin_mcp_ids = [], []
    request.ontology_runtime = {}
    request.workspace_id = request.sandbox_session_id = evaluation.session_id
    request.user_agent = evaluation_user_agent(request.user_agent)
    request.visible_subagents = [
        item
        for item in request.visible_subagents or []
        if get_builtin_subagent(item.get("agent_id")) is not None
    ]


def _confine_to_api_key(request: AgentRequest, api: AgentApiExecutionScope) -> None:
    """An agent API request gets the agent and its own sandbox, not the account's chat surface."""
    request.memory_enabled = False
    request.visible_subagents = []
    request.project_ctx = request.channel_origin = request.mode_spec = None
    request.top_level_chat = request.workflow_mode = request.plan_mode = request.turbo_mode = False
    request.sandbox_session_id = api.sandbox_session_id


async def _apply_shared_subagent_model(
    request: AgentRequest, api: Optional[AgentApiExecutionScope]
) -> Any:
    """The provider an administrator set for every sub-agent, applied to the request.

    Resolved before tools, vision and manifests so all surfaces use the same
    effective provider.
    """
    if request.user_agent is None or (
        api and api.public_chat_visitor and request.model_provider_id
    ):
        return None
    service = model_config.ModelConfigService.get_instance()
    role = await asyncio.to_thread(service.resolve, "subagent")
    if role is None:
        return None
    shared = await asyncio.to_thread(service.resolve_provider, role.provider_id)
    if shared is not None:
        request.model_provider_id = shared.provider_id
        request.model_name = shared.model_name
    return shared


async def _freeze_agent_definition(request: AgentRequest) -> Optional[str]:
    """On a desktop, pin the sub-agent's definition for the run; returns the run's capability key."""
    if not run_capabilities.has_run_capabilities():
        return request.run_id
    run_key = request.run_id or "ephemeral:" + uuid.uuid4().hex
    if request.user_agent is not None:
        request.user_agent = await asyncio.to_thread(
            capability_runtime.pin_agent_definition,
            run_key,
            str(request.current_user_id or ""),
            request.user_agent,
            scope_id=request.capability_scope,
        )
    return run_key


def _required_capabilities(request: AgentRequest) -> RequiredCapabilities:
    skill_id = str(request.required_skill_id or "").strip()
    plugin_id = str(request.required_plugin_id or "").strip()
    return RequiredCapabilities(
        connector_ids=clean_ids(request.required_mcp_ids),
        skill_id=skill_id,
        skill_name=str(request.required_skill_name or skill_id or "技能").strip(),
        plugin_id=plugin_id,
        plugin_name=str(request.required_plugin_name or plugin_id or "插件").strip(),
        plugin_skill_ids=clean_ids(request.required_plugin_skill_ids),
        plugin_mcp_ids=clean_ids(request.required_plugin_mcp_ids),
    )


async def entry_policy(request: AgentRequest, inputs: TurnInputs) -> AssemblyScope:
    """Confine the request to who it acts for, and describe that scope.

    Reads the run binding, the API key or benchmark scope and the saved approval preset.
    Writes the request's identity, model of a sub-agent and approval mode; an API key or
    benchmark run also loses the account's own capabilities. Returns the stages' ``scope``.
    """
    project_api_scope = await bind_project_api_runtime(request)
    evaluation = parse_evaluation_scope(
        owner_user_id=request.current_user_id,
        chat_id=request.chat_id,
        session_id=request.sandbox_session_id,
    )
    if evaluation is not None:
        _confine_to_evaluation(request, evaluation)
    api = parse_api_scope(
        request.agent_api_scope,
        owner_user_id=str(request.current_user_id or ""),
        chat_id=request.chat_id,
        agent_id=getattr(request.user_agent, "agent_id", None),
    )
    if api is not None:
        _confine_to_api_key(request, api)
    authority = resolve_run_authority(
        evaluation=evaluation is not None,
        credential=api is not None or project_api_scope is not None,
        profile=bool(request.profile),
    )
    shared_subagent_model = await _apply_shared_subagent_model(request, api)

    if (inherited := CURRENT_RUN_BINDING.get()) is not None:
        request.run_id = request.run_id or inherited[0]
        request.journal_owner = request.journal_owner or inherited[1]
    capability_run_key = await _freeze_agent_definition(request)

    # An explicit preset needs no read; the saved one is read once per turn.
    request.approval_mode = (
        normalize_approval_mode(request.approval_mode)
        if request.approval_mode is not None
        else await run_db(inputs.stored_approval_mode, request.current_user_id)
    )

    required = _required_capabilities(request)
    scope = AssemblyScope(
        api=api,
        evaluation=evaluation,
        authority=authority,
        capability_run_key=capability_run_key,
        shared_subagent_model=shared_subagent_model,
        required=required,
    )
    if required.plugin_id and not (required.plugin_skill_ids or required.plugin_mcp_ids):
        scope.notice(f"所选插件「{required.plugin_name}」当前没有可执行能力。")
    return scope
