"""What the main agent's turn and a direct sub-agent's turn go through alike."""

from __future__ import annotations

import asyncio
import logging
import traceback
from contextlib import aclosing
from typing import Any, AsyncIterator, Dict

import core.agent.turn.answer_review.evidence as ontology_evidence
import core.agent.turn.memory.session as memory_session
import core.agent.turn.preparation.budget as budget
import core.agent.turn.wrap_up.evolution as evolution
from core.agent.citations import allocator
from core.agent.turn.state import MemoryScope, Turn
from core.agent.turn.streaming.turn_stream import stream_turn
from core.agent.turn.wrap_up import turn_resources
from core.chat.messages import rendering
from core.foundation.harness.hooks import find_hook_paused
from core.foundation.infra.concurrency.background import cancel_and_join
from core.ontology.review import output_review_state
from core.runs.tool_effects import errors

logger = logging.getLogger(__name__)


async def run_turn(turn: Turn, *stages: AsyncIterator) -> AsyncIterator[Dict[str, Any]]:
    """Yield the events of each stage in order; however the turn ends, release what it holds."""
    try:
        for stage in stages:
            async with aclosing(stage) as events:
                async for event in events:
                    yield event
    finally:
        if turn.review_task is not None:
            await cancel_and_join(turn.review_task)
        if turn.review_owner is not None:
            output_review_state.release_output_review(
                turn.ontology_runtime, owner=turn.review_owner
            )
        if turn.stream is not None:
            await turn.stream.aclose()
        await turn_resources.close_turn(turn)


async def open_turn(turn: Turn, *, log_tag: str, log_detail: str) -> None:
    """Start reading the memory and what else the turn needs from the database, side by side."""
    context = turn.context
    turn.memory = memory = MemoryScope.from_context(context)
    logger.info(
        "[%s] user=%s scope=%s ws=%s%s enabled=%s write=%s",
        log_tag,
        memory.user_id,
        memory.scope_user_id,
        memory.workspace_id,
        log_detail,
        memory.read_enabled,
        memory.write_enabled,
    )
    chat_id = str(context.get("chat_id") or "")
    turn.session_memory, anchor_start, _ = await asyncio.gather(
        memory_session.open_turn_memory(turn),
        asyncio.to_thread(allocator.anchor_start_for_chat, chat_id or None),
        turn.inputs.load_ahead(
            memory.user_id, chat_id, saved_approval_mode=context.get("approval_mode") is None
        ),
    )
    turn.anchor_allocator = allocator.AnchorAllocator(anchor_start)


async def run_agent(turn: Turn, preparation: AsyncIterator) -> AsyncIterator[Dict[str, Any]]:
    """Prepare the agent and stream its answer.

    An error after some answer text is kept as a warning on the turn: what was said still
    gets reviewed and closed. An error with nothing to show, a hook that paused the run and
    a tool whose outcome is unknown end the turn.
    """
    try:
        for stage in (preparation, stream_turn(turn)):
            async with aclosing(stage) as events:
                async for event in events:
                    yield event
    except Exception as exc:
        logger.error("%s: %s\n%s", turn.error_event, exc, traceback.format_exc())
        turn.warnings.append(f"Streaming error: {str(exc)[:200]}")
        unknown_outcome = errors.find_tool_outcome_unknown(exc)
        if unknown_outcome is None and turn.full_response and find_hook_paused(exc) is None:
            return
        await turn_resources.close_turn(turn)
        if unknown_outcome is None or unknown_outcome is exc:
            raise
        raise unknown_outcome from exc


def meta_event(turn: Turn, *, route: str, usage: Any) -> Dict[str, Any]:
    """The turn's last event: what the finished answer cited, warned about and cost."""
    return {
        "type": "meta",
        "route": route,
        "is_markdown": rendering.looks_markdown(turn.full_response),
        "sources": [],
        "artifacts": [],
        "warnings": turn.warnings,
        "citations": turn.all_citations,
        "usage": usage,
        "context_usage": turn.streaming_agent.get_context_usage(usage),
        "_compaction_budget_inputs": budget.compaction_budget_inputs(turn.agent, turn.ctx_window),
        "ontology_governance": ontology_evidence.ontology_governance_summary(turn.ontology_runtime),
        "evolution_pending": evolution.evolution_pending_marker(
            turn.context, turn.memory.write_enabled
        ),
    }
