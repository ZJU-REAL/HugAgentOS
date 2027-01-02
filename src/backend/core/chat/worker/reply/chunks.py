"""What each workflow event does to the turn: the answer so far, the event log, the database.

:func:`consume_chunk` looks the event up in ``_HANDLERS``, at the end of the file.
"""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Dict

from core.agent.context import model_steps
from core.chat.messages.tool_log import (
    attach_subagent_step,
    build_interaction_event,
    build_thinking_event,
    build_tool_call_delta_event,
    build_tool_call_event,
    build_tool_call_start_event,
    build_tool_result_event,
)
from core.chat.worker.ending.completion import complete_turn
from core.chat.worker.reply import saving
from core.chat.worker.reply.inflight_draft import persistable_step
from core.chat.worker.reply.steering import apply_steer
from core.chat.worker.turn_state import TurnState
from core.foundation.db.threads import run_db
from core.foundation.infra.logging import get_logger
from core.foundation.infra.text.text_bounds import bound_result_for_display

logger = get_logger(__name__)


async def _record_step(turn: TurnState, step) -> None:
    # Made storable once, off the loop: a tool's full output can be large,
    # and every later write and the final commit reuse this form.
    turn.model_steps.append(await asyncio.to_thread(persistable_step, step))
    turn.draft.mark_steps()


def _opens_tool_calls(step) -> bool:
    return any(
        isinstance(block, dict) and block.get("type") == "tool_call"
        for block in step.get("blocks") or ()
    )


async def _persist_tool_result(turn: TurnState) -> None:
    """A completed tool result is durable before anything after it is published."""
    if not await saving.flush_inflight(turn) and not await saving.flush_inflight(turn):
        raise RuntimeError("Could not persist completed tool result")


async def _model_dispatch(turn: TurnState, chunk) -> None:
    await run_db(
        turn.journal.append_operation,
        turn.run_id,
        owner=turn.owner,
        operation_type="model_dispatch",
        phase="model_inflight",
        safety="replayable",
    )
    # What the previous round settled (tool cards) is durable before the
    # next model round starts — one write for all of that round's results.
    await saving.flush_inflight(turn)


async def _thinking(turn: TurnState, chunk) -> None:
    event = build_thinking_event(chunk, turn.chat_id)
    if event.get("delta"):
        turn.thinking_parts.append(str(event["delta"]))
        turn.draft.mark_text()
    await turn.emit(event)


async def _text(turn: TurnState, chunk) -> None:
    delta = chunk.get("delta", "")
    if not delta:
        return
    saving.flush_thinking(turn)
    turn.full_response += delta
    turn.segments.add_text(delta)
    turn.draft.mark_text()
    await turn.emit(
        {"type": "content", "event": "ai_message", "delta": delta, "chat_id": turn.chat_id}
    )


async def _replace_text(turn: TurnState, chunk) -> None:
    replacement = str(chunk.get("content") or "")
    turn.thinking_parts.clear()
    turn.full_response = replacement
    turn.round_block = None
    turn.thinking_log.clear()
    # Recorded steps are never changed in place (a write may be serialising
    # them): the record is replaced, and the next write sends it whole.
    turn.model_steps = model_steps.replace_final_text(
        [dict(step) for step in turn.model_steps], replacement
    )
    turn.segments.reset(preserve_compaction=True)
    turn.segments.add_text(replacement)
    turn.draft.mark_text()
    turn.draft.mark_steps()
    await turn.emit(
        {
            "type": "content_replace",
            "content": replacement,
            "reason": chunk.get("reason"),
            "chat_id": turn.chat_id,
        }
    )
    await saving.flush_inflight(turn)


async def _tool_call(turn: TurnState, chunk) -> None:
    saving.flush_thinking(turn)
    turn.round_block = None
    event = build_tool_call_event(chunk, turn.chat_id, turn.tool_calls_log)
    turn.segments.add_tools(turn.tool_calls_log)
    turn.draft.touch_card(chunk.get("tool_id"))
    # No write of its own: the model response that made this call follows
    # it as a model_step, and that step's write carries the card too —
    # before the tool runs.
    await turn.emit(event)


async def _tool_call_start(turn: TurnState, chunk) -> None:
    saving.flush_thinking(turn)
    turn.round_block = None
    await turn.emit(build_tool_call_start_event(chunk, turn.chat_id))


async def _tool_call_delta(turn: TurnState, chunk) -> None:
    await turn.emit(build_tool_call_delta_event(chunk, turn.chat_id))


async def _forward(turn: TurnState, chunk) -> None:
    """Live status only (a running tool, the context meter): shown, never persisted."""
    await turn.emit({**chunk, "chat_id": turn.chat_id})


async def _tool_result(turn: TurnState, chunk) -> None:
    step = chunk.get("model_step")
    if isinstance(step, dict):
        await _record_step(turn, step)
    event = build_tool_result_event(chunk, turn.chat_id, turn.tool_calls_log)
    turn.segments.add_tools(turn.tool_calls_log)
    turn.draft.touch_card(chunk.get("tool_id"))
    if isinstance(step, dict):
        # A producer that carries the canonical result on this event: the
        # step and its card are durable, together, before it goes out.
        await _persist_tool_result(turn)
    # Otherwise the result step was the barrier (it precedes this event)
    # and the settled card goes with the next write — at the latest when
    # the next model round starts.
    await turn.emit(event)


async def _model_step(turn: TurnState, chunk) -> None:
    step = chunk.get("step")
    if not isinstance(step, dict):
        return
    await _record_step(turn, step)
    if step.get("kind") == "tool_result":
        # The canonical result is durable before the event that
        # announces it (or, for plan tools, the plan bar) goes out.
        await _persist_tool_result(turn)
    elif _opens_tool_calls(step):
        # The calls, their cards and the text before them are on record
        # before the tools run. Steps that open no call (hook context,
        # a final answer) ride along with the next write.
        await saving.flush_inflight(turn)


async def _compaction_progress(turn: TurnState, chunk) -> None:
    turn.segments.add_compaction(chunk)
    turn.draft.mark_text()
    await turn.emit(chunk)


async def _tool_pending(turn: TurnState, chunk) -> None:
    event = {
        "type": "tool_pending",
        "chat_id": turn.chat_id,
        "reason": chunk.get("reason", "llm_buffering"),
    }
    if chunk.get("scope"):
        event["scope"] = chunk["scope"]
    await turn.emit(event)


async def _subagent_event(turn: TurnState, chunk) -> None:
    try:
        parent_tool_id = str(chunk.get("parent_tool_id", "") or "")
        # Only a changed card is re-serialized at the next write.
        if attach_subagent_step(turn.tool_calls_log, parent_tool_id, chunk):
            turn.draft.touch_card(parent_tool_id)
    except Exception:
        logger.debug("attach_subagent_step failed (ignored)", exc_info=True)
    chunk["chat_id"] = turn.chat_id
    await turn.emit(bound_result_for_display(chunk)[0])


async def _interaction(turn: TurnState, chunk) -> None:
    await turn.emit(build_interaction_event(chunk["type"], chunk, turn.chat_id))


async def _plan_update(turn: TurnState, chunk) -> None:
    await turn.emit(
        {
            "type": "plan_update",
            "chat_id": turn.chat_id,
            "title": chunk.get("title", ""),
            "steps": chunk.get("steps", []),
        }
    )


async def _ontology(turn: TurnState, chunk) -> None:
    await turn.emit(bound_result_for_display({**chunk, "chat_id": turn.chat_id})[0])


_HANDLERS: Dict[Any, Callable[[Any, Dict[str, Any]], Awaitable[None]]] = {
    "model_dispatch": _model_dispatch,
    "thinking": _thinking,
    "ai_message": _text,
    "content": _text,
    "content_replace": _replace_text,
    "steer_applied": apply_steer,
    "tool_call": _tool_call,
    "tool_call_start": _tool_call_start,
    "tool_call_delta": _tool_call_delta,
    "tool_progress": _forward,
    "tool_result": _tool_result,
    "model_step": _model_step,
    "compaction_progress": _compaction_progress,
    "context_usage": _forward,
    "tool_pending": _tool_pending,
    "subagent_event": _subagent_event,
    "file_confirm": _interaction,
    "design_pick": _interaction,
    "user_question": _interaction,
    "user_question_resolved": _interaction,
    "plan_update": _plan_update,
    "ontology_activation": _ontology,
    "ontology_gate": _ontology,
    "ontology_review": _ontology,
    "ontology_repair": _ontology,
    "ontology_revision": _ontology,
    "ontology_revision_thinking": _ontology,
    "meta": complete_turn,
}


async def consume_chunk(turn: TurnState, chunk) -> None:
    """Apply one workflow event. Heartbeats and events no client knows are dropped."""
    handler = _HANDLERS.get(chunk.get("type"))
    if handler is not None:
        await handler(turn, chunk)
