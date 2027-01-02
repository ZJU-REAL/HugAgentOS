"""Assembly stage: the run's state, permission gate, hooks and final toolkit."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agentscope.permission import PermissionBehavior, PermissionContext, PermissionRule
from agentscope.tool import Toolkit
from core.agent.assembly.capability_selection import CapabilitySelection
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope
from core.agent.assembly.selection.project_environment import project_environment_hook
from core.agent.assembly.tools.assembled import AssembledTools
from core.agent.citations.hook import citation_hook
from core.agent.context.additions.attachment_hook import attachment_context_hook
from core.agent.context.additions.reasoning_hooks import iteration_budget_hook
from core.agent.context.additions.workspace_hooks import plan_hooks, workspace_pin_hooks
from core.agent.loop.hooks.agentscope_hook_adapter import AgentScopeHookAdapter
from core.agent.loop.state import AgentRuntimeState
from core.agent.tools.permissions import ToolPermissionService
from core.agent.tools.permissions.hook import ToolPermissionHook
from core.agent.tools.sandbox.deliveries import Deliveries
from core.evolution.profiles.stall_hook import stall_hooks
from core.foundation.db.threads import run_db
from core.foundation.harness import registry, run_overrides
from core.foundation.harness.registry.core_services import create_steering_policy
from core.models.selection_hook import model_selection_hook
from core.ontology.enforcement.tool_hook import ontology_tool_hooks
from core.workspace.sandbox.commands.completion_hook import command_completion_hooks
from core.workspace.sandbox.permissions.tickets import PermissionRuntime
from core.workspace.sandbox.permissions.tool_specs import ToolPermissionRegistry


@dataclass(frozen=True)
class AgentRuntime:
    """What the agent runs on besides its model and prompt."""

    state: AgentRuntimeState
    hooks: AgentScopeHookAdapter
    toolkit: Toolkit
    native_tool_names: set[str]


async def middleware_stack(
    request: AgentRequest,
    scope: AssemblyScope,
    selection: CapabilitySelection,
    tools: AssembledTools,
    model: Any,
    *,
    model_pinned: bool,
) -> AgentRuntime:
    """Everything the agent runs on besides its model and prompt.

    Reads the request, the ontology runtime and every registered tool. Changes none of them:
    it returns the run's state, its sealed hooks and the final toolkit.
    """
    native_tool_names = {tool.name for tool in tools.native}
    permissions = _permission_service(request, scope, tools)
    state = _run_state(request, tools, model, model_pinned=model_pinned)
    state.permission_context.allow_rules = _allow_all(
        native_tool_names
        | {str(schema.get("function", {}).get("name") or "") for schema in tools.schemas} - {""}
    )
    hooks = await _build_hooks(request, scope, selection, tools, ToolPermissionHook(permissions))

    # By now every tool (including any subagent tools) is registered → construct the final Toolkit.
    toolkit = tools.build_toolkit(request, scope, selection.prepared)
    toolkit.set_tool_permission_service(permissions)
    overrides = run_overrides.current()
    if overrides is not None and overrides.tool_hooks is not None:
        # Run-scoped tool policy (shadow replay / block) sees the final toolkit.
        for spec in overrides.tool_hooks(toolkit):
            hooks.bus.register(spec)
    # Every hook of this run is registered: freeze the stage inventory.
    hooks.bus.seal()
    return AgentRuntime(state, hooks, toolkit, native_tool_names)


def _permission_service(
    request: AgentRequest, scope: AssemblyScope, tools: AssembledTools
) -> ToolPermissionService:
    governed = ToolPermissionRegistry()
    for name, spec in tools.native.permission_specs.items():
        governed.register(name, spec, source="tool_collector")
    return ToolPermissionService(
        governed,
        PermissionRuntime(
            sandbox_session_id=tools.sandbox_session,
            project_scope=tools.project_scope,
            chat_id=request.chat_id,
            user_id=request.current_user_id,
            interactive=tools.interactive,
            approval_available=tools.approval_available,
            default_allow=scope.authority.unattended
            or run_overrides.approves_all()
            or default_allow_builtin_tools(
                channel_origin=request.channel_origin, automation_run=request.automation_run
            ),
            approval_mode=request.approval_mode,
            read_only=request.read_only,
            authority=scope.authority,
        ),
    )


def default_allow_builtin_tools(
    *, channel_origin: dict[str, Any] | None, automation_run: bool
) -> bool:
    """Whether this trusted unattended entry point bypasses built-in policy."""
    return bool((channel_origin or {}).get("channel_id") or automation_run)


def _run_state(
    request: AgentRequest, tools: AssembledTools, model: Any, *, model_pinned: bool
) -> AgentRuntimeState:
    return AgentRuntimeState(
        # The effective model name is read directly off the model object (the AS2 attribute is .model), same source as the compression window
        model_name=getattr(model, "model", None) or request.model_name or "",
        model_pinned=model_pinned,
        model_provider_id=request.model_provider_id or "",
        chat_mode=request.chat_mode,
        user_id=request.current_user_id,
        chat_id=request.chat_id,
        run_id=request.run_id,
        journal_owner=request.journal_owner,
        capability_scope=request.capability_scope,
        ontology_enabled=bool(tools.ontology_runtime.get("enabled")),
        ontology_runtime=tools.ontology_runtime,
        permission_context=PermissionContext(),
    )


def _allow_all(tool_names: set[str]) -> dict[str, list[PermissionRule]]:
    """Let every registered tool through AgentScope's own permission engine.

    It remains a coarse first gate. Names in the permission registry additionally
    pass the permission hook and the final Toolkit ticket guard.
    """
    return {
        name: [
            PermissionRule(
                tool_name=name,
                rule_content="",
                behavior=PermissionBehavior.ALLOW,
                source="jx_permission_manifest",
            )
        ]
        for name in tool_names
    }


async def _build_hooks(
    request: AgentRequest,
    scope: AssemblyScope,
    selection: CapabilitySelection,
    tools: AssembledTools,
    permission_policy: ToolPermissionHook,
) -> AgentScopeHookAdapter:
    """Register the run's hooks. Within one stage and priority they run in this order."""
    # A shadow run has no durable chat_runs row, so it cannot keep a tool-effect ledger.
    hooks = AgentScopeHookAdapter(
        permission_policy=permission_policy, durable_tools=run_overrides.durable_tools()
    )
    specs: list[Any] = []
    steering = None
    if request.profile:
        profile = registry.agent_profile(request.profile)
        steering = profile.steering(request)
        specs += await run_db(profile.hooks, request)
    steering = steering or create_steering_policy()
    specs += steering.specs()
    if getattr(steering, "interrupt_tools", False) and hasattr(steering, "wait_for_steer"):
        hooks.tool_interrupt = steering
    if request.project_environment is not None:
        specs.append(project_environment_hook(request))
    if scope.for_account:
        specs += command_completion_hooks()
    specs += [permission_policy.spec(), model_selection_hook(), citation_hook()]
    specs += ontology_tool_hooks(tools.ontology_runtime)
    specs += stall_hooks(selection.profile.intervention_rules)
    specs += [attachment_context_hook(), iteration_budget_hook()]
    specs += workspace_pin_hooks(allow_finish=scope.for_account)
    if scope.for_account:
        hooks.deliveries = Deliveries.of_run(
            user_id=request.current_user_id,
            chat_id=request.chat_id,
            session_id=tools.sandbox_session,
            scope=tools.project_scope,
        )
    if tools.plan_tool:
        specs += plan_hooks()
    specs += registry.hook_specs(request)
    for spec in specs:
        hooks.bus.register(spec)
    return hooks
