"""Assembly stage: construct the agent and hand it to the tools that refer to it."""

from __future__ import annotations

from typing import Any, Optional

from agentscope.agent import InjectionConfig, ModelConfig, ReActConfig
from core.agent.api_access import tools as api_tools
from core.agent.assembly.capability_selection import CapabilitySelection
from core.agent.assembly.construction.execution_budget import ExecutionBudget
from core.agent.assembly.construction.middleware_stack import AgentRuntime
from core.agent.assembly.construction.run_evidence import RunEvidence
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope, logger
from core.agent.assembly.tools.assembled import AssembledTools
from core.agent.context.offloader import SandboxOffloader
from core.agent.loop.compacting_agent import CompactingAgent
from core.foundation.config.settings import settings
from core.workspace.sandbox import factory as sandbox_factory


async def construct_agent(
    request: AgentRequest,
    scope: AssemblyScope,
    selection: CapabilitySelection,
    tools: AssembledTools,
    runtime: AgentRuntime,
    budget: ExecutionBudget,
    model: Any,
    evidence: RunEvidence,
) -> tuple[CompactingAgent, list[Any]]:
    """Construct the agent on everything the earlier stages settled.

    Reads all of it. Writes only the back references of ``tools``: what ``load_plugin``,
    ``call_subagent`` and the MCP callbacks need of the agent they run in. Returns the agent
    and the MCP clients whose closing releases the run's leases (chat-owned STDIO sessions
    expire independently).
    """
    # CompactingAgent, not the bare framework Agent: its compress_context
    # override is what routes the ReAct step boundary into the one compaction
    # engine and persists the checkpoint (see core/agent/loop/compacting_agent.py).
    agent = CompactingAgent(
        name=budget.agent_name,
        system_prompt=evidence.system_prompt,
        model=model,
        toolkit=runtime.toolkit,
        middlewares=[runtime.hooks],
        state=runtime.state,
        context_config=budget.context_config,
        model_config=ModelConfig(max_retries=3, fallback_model=None),
        injection_config=InjectionConfig(inject_runtime_state=False),
        react_config=ReActConfig(
            max_iters=budget.max_iters, interruption_raise_cancelled_error=True
        ),
        offloader=_offloader(request, scope, tools),
    )
    agent._jx_prepared_capabilities = selection.prepared
    # Stamp the console-resolved trigger ratio so the step-boundary compaction
    # check stays a pure computation (resolving it per step would put a DB read,
    # and a seed write on a cold config cache, inside the ReAct loop).
    agent._jx_trigger_ratio = budget.trigger_ratio
    await evidence.attach(agent, tools.schemas)

    for resource in tools.mcp_resources:
        if resource.interactions is not None:
            resource.interactions.agent = agent
    clients = list(tools.mcp_resources)
    if (plugin_runtime := tools.plugin_runtime) is not None:
        # load_plugin mutates the toolkit and the permission context mid-run, and the clients
        # it connects join this same list, so the caller's teardown covers them.
        plugin_runtime.close_list = clients
        plugin_runtime.agent = agent
        plugin_runtime.request = request
        plugin_runtime.read_only = request.read_only
        plugin_runtime.toolkit = runtime.toolkit
        plugin_runtime.permission_context = runtime.state.permission_context
        if selection.prepared is not None:
            plugin_runtime.prepared_run = selection.prepared
            plugin_runtime.prepared_servers = selection.servers.prepared_configs
            plugin_runtime.plugin_directory = selection.plugins.directory
    # call_subagent extracts shared context from the agent it runs in.
    if tools.subagent_ref is not None:
        tools.subagent_ref["agent"] = agent
    return agent, clients


def _offloader(
    request: AgentRequest, scope: AssemblyScope, tools: AssembledTools
) -> Optional[SandboxOffloader]:
    """Spills overlong tool results to the tool workspace's .offload/ directory.

    The session is the one Bash and Read use; without sandbox tools nothing could
    read the files back, so there is no offloader either.
    """
    if request.disable_tools or not settings.sandbox.enabled:
        return None
    try:
        if scope.api is not None:
            return SandboxOffloader(
                api_tools.isolated_sandbox_provider(),
                tools.sandbox_session,
                user_id=scope.api.sandbox_user_id,
            )
        return SandboxOffloader(
            sandbox_factory.get_sandbox_provider(),
            tools.sandbox_session,
            user_id=request.current_user_id,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[factory] offloader 初始化跳过: %s", exc)
        return None
