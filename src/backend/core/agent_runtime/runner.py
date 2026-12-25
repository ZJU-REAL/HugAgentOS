"""Coordinate the main agent lifecycle."""

from __future__ import annotations

import asyncio
import logging
import traceback
from contextlib import aclosing as _aclosing
from typing import Any, Dict, List

import core.agent_runtime.direct as direct
import core.agent_runtime.integrations.ontology_evidence as ontology_evidence
import core.agent_runtime.skills as skills
import core.agent_runtime.targets as targets
import core.chat.plan_progress as plan_progress
from core.agent_runtime import prepare_main, stream_main, turn_resources
from core.agent_runtime._turn_common import (
    build_meta_event,
    init_turn_memory_and_state,
    run_ontology_review_phase,
    teardown_turn_resources,
)
from core.agent_runtime.integrations import post_turn
from core.agent_runtime.main_state import MainTurn
from core.db.threads import run_db
from core.harness.hooks import find_hook_paused
from core.llm.factory.turn_inputs import TurnInputs
from core.llm.tools.plan_update import close_plan_at_turn_end
from core.ontology import runtime_pack, runtime_policy
from core.runs.tool_effects import errors

logger = logging.getLogger(__name__)


async def astream_chat_workflow(
    *, session_messages: List[Dict[str, Any]], user_message: str, context: Dict[str, Any]
):
    """Stream a chat turn and close its resources on every consumer exit."""
    turn = MainTurn(context=context, session_messages=session_messages, user_message=user_message)
    try:
        async with _aclosing(_stream_turn(turn)) as stream:
            async for event in stream:
                yield event
    finally:
        await teardown_turn_resources(turn)


async def _stream_turn(turn: MainTurn):
    """Stream route -> handoff -> target execution."""
    from core.harness.registry.evaluation import apply_evaluation_scope
    from core.llm.api_runtime.agent import apply_api_scope

    turn.context = apply_evaluation_scope(apply_api_scope(turn.context))

    _agent_id = targets._direct_agent_id_from_context(turn.context)
    if _agent_id:
        async with _aclosing(
            direct._astream_subagent_direct(
                agent_id=_agent_id,
                session_messages=turn.session_messages,
                user_message=turn.user_message,
                context=turn.context,
            )
        ) as direct_stream:
            async for chunk in direct_stream:
                yield chunk
        return

    _request_ontology_runtime = turn.context.get("ontology_runtime")
    if not isinstance(_request_ontology_runtime, dict):
        _request_ontology_runtime = {}
        turn.context["ontology_runtime"] = _request_ontology_runtime
    for skill_id in skills._explicit_skill_ids_from_context(turn.context):
        await asyncio.to_thread(
            runtime_policy.resolve_runtime_asset_tags,
            runtime=_request_ontology_runtime,
            kind="skill",
            asset_id=skill_id,
            user_id=str(turn.context.get("user_id", "") or ""),
        )
        activations = runtime_pack.activate_runtime_for_asset(
            _request_ontology_runtime,
            kind="skill",
            asset_id=skill_id,
        )
        if activations:
            await asyncio.to_thread(
                ontology_evidence._record_ontology_activations,
                activations,
                _request_ontology_runtime,
                turn.context,
            )

    turn_inputs = TurnInputs()
    _mem0_chat_id, _mem0_scope_user_id, _mem0_write_enabled = await init_turn_memory_and_state(
        turn,
        user_message=turn.user_message,
        turn_inputs=turn_inputs,
        log_tag="memory",
        extra_log=f" chat={turn.context.get('chat_id') or turn.context.get('conversation_id')}",
        ontology_runtime=_request_ontology_runtime,
    )
    warnings: List[str] = []
    turn.last_plan = None
    _stream_errored = False

    try:
        async with _aclosing(prepare_main.prepare_main(turn, turn_inputs)) as phase:
            async for event in phase:
                yield event
        async with _aclosing(stream_main.stream_main(turn)) as phase:
            async for event in phase:
                yield event
    except Exception as e:
        logger.error("stream_workflow_error: %s\n%s", e, traceback.format_exc())
        warnings.append(f"Streaming error: {str(e)[:200]}")
        _stream_errored = True

        unknown_outcome = errors.find_tool_outcome_unknown(e)
        if unknown_outcome is not None:
            await turn_resources.close_turn(turn)
            if unknown_outcome is e:
                raise
            raise unknown_outcome from e

        if not turn.full_response or find_hook_paused(e) is not None:
            await turn_resources.close_turn(turn)
            raise

    async for review_event in run_ontology_review_phase(turn, user_message=turn.user_message):
        yield review_event

    turn_resources.close_turn_in_background(turn)

    if turn.last_plan and turn.full_response and not _stream_errored:
        _plan_chat_id = str(turn.context.get("chat_id") or "")
        _closed = close_plan_at_turn_end(
            turn.last_plan,
            wrapped_up=turn.plan_wrapped_up,
            job_live=bool(_plan_chat_id)
            and await run_db(plan_progress.chat_has_live_job, _plan_chat_id),
        )
        if _closed:
            turn.last_plan = _closed
            await run_db(plan_progress.save_plan_progress, _plan_chat_id, _closed)
            yield {"type": "plan_update", **_closed}

    if turn.last_plan:
        await run_db(plan_progress.settle_unless_job_live, str(turn.context.get("chat_id") or ""))

    _main_usage = await turn.streaming_agent.aget_usage()
    _main_context_usage = turn.streaming_agent.get_context_usage(_main_usage)
    yield build_meta_event(
        turn,
        route="main",
        warnings=warnings,
        usage=_main_usage,
        context_usage=_main_context_usage,
        mem0_write_enabled=_mem0_write_enabled,
    )

    await post_turn.finish(
        context=turn.context,
        user_message=turn.user_message,
        full_response=turn.full_response,
        agent=turn.streaming_agent,
        memory_task=turn.session_memory.retrieval_task,
        memory_user_id=turn.memory_user_id,
        workspace_id=turn.memory_workspace_id,
        chat_id=_mem0_chat_id,
        scope_user_id=_mem0_scope_user_id,
        write_enabled=_mem0_write_enabled,
        assemble_episode=not turn.context.get("evaluation_session"),
    )
