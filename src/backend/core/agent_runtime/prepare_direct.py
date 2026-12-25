"""Assemble a directly selected agent and its contextual input."""

from __future__ import annotations

import logging
import time as _time

import core.agent_runtime.budget as budget
import core.llm.factory as factory
from core.agent_runtime._turn_common import (
    init_stream_tracking,
    inject_turn_session_blocks,
    shared_executor_kwargs,
)
from core.agent_runtime.direct_state import DirectTurn
from core.llm.citations import allocator
from core.llm.runtime import streaming

logger = logging.getLogger(__name__)


async def prepare_direct(turn: DirectTurn):
    yield {"type": "thinking", "message": "正在连接子智能体..."}
    for ontology_event in turn.ontology_runtime.get("runtime_events", []):
        yield dict(ontology_event)
    turn.ontology_event_cursor = len(turn.ontology_runtime.get("runtime_events", []))

    turn.agent, turn.mcp_clients = await factory.create_agent_executor(
        **shared_executor_kwargs(turn),
        # The factory takes the sub-agent's own capability lists from user_agent.
        enabled_mcp_ids=None,
        enabled_skill_ids=None,
        enabled_kb_ids=None,
        agent_api_scope=turn.context.get("agent_api_scope"),
        user_agent=turn.user_agent,
    )

    logger.info("[subagent] agent created in %.0fms", (_time.monotonic() - turn.wf_start) * 1000)
    _, turn.ctx_window = budget._resolve_agent_model_runtime(
        turn.agent, str(turn.context.get("model_name", ""))
    )

    # 证据锚点：把发号器绑到 agent 上（中间件与本函数由此共享同一个计数器；
    # 仅靠 ContextVar 不行——本函数是 async generator，与 agent 执行所在的
    # task 上下文不互通）
    allocator.attach_allocator(turn.agent, turn.anchor_allocator)

    await inject_turn_session_blocks(
        turn,
        skip_identity=bool(
            turn.context.get("agent_api_scope") or turn.context.get("evaluation_session")
        ),
    )
    turn.streaming_agent = streaming.StreamingAgent(turn.agent, turn.mcp_clients)
    init_stream_tracking(turn)

    # Never keep a ContextVar token alive across an async-generator
    # ``yield``. The consumer may resume this generator in a copied
    # context, making reset(token) fail with "created in a different
    # Context". Enter the audit scope only while advancing the underlying
    # agent stream; tool execution and persistence happen during anext().
    turn.direct_stream = turn.streaming_agent.stream(
        turn.session_messages, turn.context
    ).__aiter__()
