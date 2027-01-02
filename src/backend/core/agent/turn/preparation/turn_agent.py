"""Build the turn's agent and wire it to the turn."""

from __future__ import annotations

from typing import Any

import core.agent.turn.preparation.budget as budget
import core.agent.turn.preparation.targets as targets
from core.agent import assembly
from core.agent.citations import allocator
from core.agent.loop.streaming import streaming_agent
from core.agent.turn.state import Turn


def turn_request(turn: Turn, **own: Any) -> assembly.AgentRequest:
    """What the turn's context asks of any agent, plus what this kind of agent adds."""
    ctx = turn.context
    return assembly.AgentRequest(
        current_user_id=str(ctx.get("user_id", "")),
        # Also keys the persistent sandbox that mounts the user's lark/dws/email credentials;
        # without it those CLIs report "not configured".
        chat_id=ctx.get("chat_id"),
        run_id=str(ctx.get("run_id") or "") or None,
        journal_owner=str(ctx.get("journal_owner") or "") or None,
        workspace_id=turn.memory.workspace_id,
        sandbox_session_id=ctx.get("sandbox_session_id"),
        project_ctx=targets.extract_project_ctx(ctx),
        channel_origin=ctx.get("channel_origin"),
        automation_run=bool(ctx.get("automation_run")),
        model_name=str(ctx.get("model_name", "")),
        model_provider_id=str(ctx.get("model_provider_id", "") or ""),
        chat_mode=str(ctx.get("chat_mode", "") or ""),
        reranker_enabled=bool(ctx.get("reranker_enabled", False)),
        memory_enabled=turn.memory.read_enabled,
        ontology_runtime=ctx.get("ontology_runtime"),
        approval_mode=ctx.get("approval_mode"),
        required_skill_id=str(ctx.get("skill_id") or "") or None,
        required_skill_name=str(ctx.get("skill_name") or "") or None,
        required_plugin_id=str(ctx.get("plugin_id") or "") or None,
        required_plugin_name=str(ctx.get("plugin_name") or "") or None,
        required_plugin_skill_ids=ctx.get("plugin_skill_ids"),
        required_plugin_mcp_ids=ctx.get("plugin_mcp_ids"),
        **own,
    )


async def assemble_agent(turn: Turn, request: assembly.AgentRequest) -> None:
    """Build the agent and put it, its clients and its model's window on the turn."""
    turn.agent, turn.mcp_clients = await assembly.create_agent_executor(request, turn.inputs)
    # 证据锚点：把发号器绑到 agent 上（中间件与本轮由此共享同一个计数器；仅靠 ContextVar
    # 不行——本轮是 async generator，与 agent 执行所在的 task 上下文不互通）
    allocator.attach_allocator(turn.agent, turn.anchor_allocator)
    # Read off the model object; an unconfigured window raises rather than running with a wrong one.
    turn.model_name, turn.ctx_window = budget.resolve_agent_model_runtime(
        turn.agent, str(turn.context.get("model_name", ""))
    )
    turn.streaming_agent = streaming_agent.StreamingAgent(turn.agent, turn.mcp_clients)
