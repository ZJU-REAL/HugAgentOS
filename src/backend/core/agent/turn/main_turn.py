"""One chat turn with the main agent. Read it from top to bottom:

1. preparation: what the user picked, which sub-agents and which chat mode apply;
2. memory: start reading it early, put it in front of the conversation later;
3. assembly: build the agent (``core.agent.assembly.build``);
4. loop and streaming: the agent reasons and calls tools (``core.agent.loop``) while its
   output is translated into chat events (``streaming.turn_stream``);
5. answer review: check the answer against the active ontology, repair it if needed;
6. wrap-up: release resources, settle the plan, report usage, hand over to memory.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, AsyncIterator, Dict, List

import core.agent.turn.direct_turn as direct_turn
import core.agent.turn.preparation.intent_routing as intent_routing
import core.agent.turn.preparation.skills as skills
import core.agent.turn.preparation.subagents as subagents
import core.agent.turn.preparation.targets as targets
from core.agent.api_access.scope import apply_api_scope
from core.agent.turn.answer_review.review import review_turn_answer
from core.agent.turn.memory.session import add_identity_and_memory
from core.agent.turn.phases import meta_event, open_turn, run_agent, run_turn
from core.agent.turn.preparation.main_agent import assemble_main_agent, compact_history
from core.agent.turn.state import MainTurn
from core.agent.turn.wrap_up import plan, post_turn, turn_resources
from core.foundation.harness.registry.evaluation import apply_evaluation_scope

logger = logging.getLogger(__name__)


def astream_chat_workflow(
    *, session_messages: List[Dict[str, Any]], user_message: str, context: Dict[str, Any]
) -> AsyncIterator[Dict[str, Any]]:
    """The events of one chat turn; closing the stream at any point releases the turn."""
    context = apply_evaluation_scope(apply_api_scope(context))
    message = {"session_messages": session_messages, "user_message": user_message}
    if agent_id := targets.direct_agent_id_from_context(context):
        return direct_turn.astream_subagent_direct(agent_id=agent_id, context=context, **message)
    turn = MainTurn(context=context, **message)
    return run_turn(turn, run_agent(turn, _prepare(turn)), review_turn_answer(turn), _wrap_up(turn))


async def _prepare(turn: MainTurn) -> AsyncIterator[Dict[str, Any]]:
    """Build the agent and the conversation it answers (stages 1 to 3)."""
    started = time.monotonic()
    await skills.activate_selected_skills(turn)
    yield {"type": "thinking", "message": "正在分析您的问题..."}
    for event in turn.take_ontology_events():
        yield event

    # These reads need nothing of each other. Routing (mode_slug=auto) opens here so that
    # the agent is built for a real mode.
    chat_id = turn.context.get("chat_id") or turn.context.get("conversation_id")
    _, directory, route = await asyncio.gather(
        open_turn(turn, log_tag="memory", log_detail=f" chat={chat_id}"),
        subagents.load_directory(turn),
        intent_routing.start(turn),
    )
    subagents.select(turn, *directory)
    # 智能路由：识别开始就发卡片；先按当前模式（首轮按回退模式）装配，
    # 识别请求复用这个 agent 的前缀，结论要换模式时才重新装配。
    if route is not None:
        yield intent_routing.call_event(route)
        if route.settled:
            yield intent_routing.result_event(route)

    await assemble_main_agent(turn)
    logger.info("[workflow] agent created in %.0fms", (time.monotonic() - started) * 1000)

    await skills.add_selected_skill_hint(turn)
    subagents.add_delegation_hint(turn)
    # Before the memory goes in: it is added again every turn, never kept in a summary.
    await compact_history(turn)
    await add_identity_and_memory(turn, skip_identity=bool(turn.context.get("evaluation_session")))

    if route is not None:
        assembled_for = route.provisional_slug
        mode = await intent_routing.decide(turn, route)
        if not route.settled:
            yield intent_routing.result_event(route)
        if mode != assembled_for:
            # 换模式：按新模式重装 agent；历史、压缩与会话块不变。
            await turn_resources.release_agent(turn)
            await assemble_main_agent(turn)


async def _wrap_up(turn: MainTurn) -> AsyncIterator[Dict[str, Any]]:
    """Close the finished turn (stage 6)."""
    turn_resources.close_turn_in_background(turn)
    async for event in plan.settle(turn):
        yield event
    usage = await turn.streaming_agent.aget_usage()
    yield meta_event(turn, route="main", usage=usage)
    await post_turn.finish(turn)
