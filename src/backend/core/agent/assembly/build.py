"""Build an agent, stage by stage.

What travels through the stages:

- ``request``: what the caller asked for. ``entry_policy`` confines it to the run's scope
  and the selection stages narrow its enabled id lists; later stages only read it.
- ``scope`` (:class:`AssemblyScope`): who the agent acts for. Read-only, except that any
  stage may add a notice for the user.
- ``selection`` (:class:`CapabilitySelection`): filled by the selection stages.
- ``tools`` (:class:`AssembledTools`) and ``draft`` (:class:`PromptDraft`): filled by the
  tool and prompt stages.
"""

from __future__ import annotations

import asyncio
from typing import List, Optional, Tuple

from agentscope.agent import Agent
from agentscope.mcp import MCPClient
from core.agent.assembly.capability_selection import CapabilitySelection
from core.agent.assembly.construction.agent_construction import construct_agent
from core.agent.assembly.construction.execution_budget import execution_budget
from core.agent.assembly.construction.middleware_stack import middleware_stack
from core.agent.assembly.construction.model_selection import model_selection
from core.agent.assembly.construction.run_evidence import RunEvidence
from core.agent.assembly.prompts.context import append_run_context
from core.agent.assembly.prompts.draft import PromptDraft
from core.agent.assembly.prompts.system import write_system_prompt
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.selection.device_bindings import device_bindings
from core.agent.assembly.selection.entry_policy import entry_policy
from core.agent.assembly.selection.mode_bindings import mode_bindings
from core.agent.assembly.selection.profile_selection import profile_selection
from core.agent.assembly.selection.progressive_bindings import progressive_bindings
from core.agent.assembly.selection.project_environment import bind_project_environment
from core.agent.assembly.selection.server_selection import server_selection
from core.agent.assembly.selection.sticky_capabilities import sticky_capabilities
from core.agent.assembly.selection.subagent_bindings import subagent_bindings
from core.agent.assembly.tools.interactive import interactive_tools
from core.agent.assembly.tools.mcp_connections import mcp_connections
from core.agent.assembly.tools.native import native_tools
from core.agent.assembly.tools.skill_registration import skill_registration
from core.agent.assembly.tools.tool_surface import tool_surface
from core.agent.assembly.turn_inputs import TurnInputs
from core.agent.mcp.cleanup import close_factory_clients_on_error
from core.foundation.harness.registry.run_capabilities import prepare_run_capabilities
from prompts import kb_lite_section


@close_factory_clients_on_error
async def create_agent_executor(
    request: AgentRequest, inputs: Optional[TurnInputs] = None
) -> Tuple[Agent, List[MCPClient]]:
    """Build the agent ``request`` describes; returns it and the MCP clients to close after it.

    ``request`` is used up: the stages narrow it in place. ``inputs`` holds what the turn
    has already loaded, shared by every assembly of one turn (intent routing may rebuild
    the agent); without it this assembly loads its own.
    """
    inputs = inputs or TurnInputs()
    scope = await entry_policy(request, inputs)
    environment = await bind_project_environment(request)
    selection = CapabilitySelection()

    def stay_in_project() -> None:
        if environment is not None:
            environment.narrow(request, selection)

    # What the agent may use. A project's environment bounds each stage's result.
    await subagent_bindings(request, scope, selection)
    await mode_bindings(request, scope, selection)
    await sticky_capabilities(request, inputs, scope, selection)
    if environment is not None:
        environment.restrict_sticky(selection.sticky)
        await asyncio.to_thread(environment.restrict, request)
    await progressive_bindings(request, inputs, scope, selection)
    stay_in_project()
    await profile_selection(request, inputs, scope, selection)
    draft = PromptDraft.begin(request, selection)
    stay_in_project()
    await server_selection(request, scope, selection)
    stay_in_project()
    if (device := await prepare_run_capabilities(request, scope, selection)) is not None:
        selection.device, selection.plugins = device, device.plugins or selection.plugins
    stay_in_project()
    await device_bindings(request, scope, selection)

    # The tools, and the prompt that describes them.
    kb_catalog = _start_kb_catalog_section(request)
    tools = await mcp_connections(request, scope, selection.servers)
    await skill_registration(request, scope, selection.prepared, tools)
    await interactive_tools(request, scope, selection.mode, tools)
    await native_tools(request, scope, selection, tools)
    await tool_surface(request, scope, selection.prepared, tools)
    await write_system_prompt(
        request, scope, selection, tools, draft, kb_catalog=await kb_catalog if kb_catalog else ""
    )
    await append_run_context(request, scope, selection.profile, tools, draft)

    # The agent that runs them.
    model_pinned, model = await model_selection(request, scope)
    budget = execution_budget(request, scope, selection, draft, model)
    runtime = await middleware_stack(
        request, scope, selection, tools, model, model_pinned=model_pinned
    )
    evidence = RunEvidence(
        request, selection, draft.manifest, draft.text, runtime.native_tool_names
    )
    agent, clients = await construct_agent(
        request, scope, selection, tools, runtime, budget, model, evidence
    )
    scope.log_step("agent created, TOTAL setup done")
    return agent, clients


def _start_kb_catalog_section(request: AgentRequest):
    """Render the knowledge base list while the tools connect; None when there is none."""
    if request.profile or not request.enabled_kb_ids:
        return None
    task = asyncio.create_task(
        asyncio.to_thread(kb_lite_section.build_kb_catalog_section, list(request.enabled_kb_ids)),
        name="kb-catalog-section",
    )
    task.add_done_callback(lambda t: t.cancelled() or t.exception())
    return task
