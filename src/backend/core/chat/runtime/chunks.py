"""Apply workflow events to chat output and durable projections."""

from __future__ import annotations

import asyncio

import core.llm.runtime.model_steps as model_steps
from core.chat.runtime.inflight_draft import persistable_step
from core.infra.text_bounds import bound_result_for_display
from core.chat.tool_log import (
    attach_subagent_step,
    build_interaction_event,
    build_thinking_event,
    build_tool_call_delta_event,
    build_tool_call_event,
    build_tool_call_start_event,
    build_tool_result_event,
)
from core.db.threads import run_db
from core.infra.logging import get_logger


from core.chat.runtime import completion, snapshots, steering

logger = get_logger(__name__)


async def _record_step(turn, step) -> None:
    # Made storable once, off the loop: a tool's full output can be large,
    # and every later write and the final commit reuse this form.
    turn.model_steps.append(await asyncio.to_thread(persistable_step, step))
    turn.draft.mark_steps()


def _opens_tool_calls(step) -> bool:
    return any(
        isinstance(block, dict) and block.get("type") == "tool_call"
        for block in step.get("blocks") or ()
    )


async def _persist_tool_result(turn) -> None:
    """A completed tool result is durable before anything after it is published."""
    if not await snapshots._flush_inflight(turn) and not await snapshots._flush_inflight(turn):
        raise RuntimeError("Could not persist completed tool result")


async def consume_chunk(turn, chunk):
    chunk_type = chunk.get("type")
    if chunk_type == "model_dispatch":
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
        await snapshots._flush_inflight(turn)
    elif chunk_type == "thinking":
        _thinking_evt = build_thinking_event(chunk, turn.chat_id)
        if _thinking_evt.get("delta"):
            turn.thinking_parts.append(str(_thinking_evt["delta"]))
            turn.draft.mark_text()
        await turn.emit(_thinking_evt)
    elif chunk_type in {"ai_message", "content"}:
        delta = chunk.get("delta", "")
        if delta:
            snapshots._flush_thinking(turn)
            turn.full_response += delta
            turn.segments.add_text(delta)
            turn.draft.mark_text()
            await turn.emit(
                {"type": "content", "event": "ai_message", "delta": delta, "chat_id": turn.chat_id}
            )
    elif chunk_type == "content_replace":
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
        await snapshots._flush_inflight(turn)
    elif chunk_type == "steer_applied":
        await steering.apply_steer(turn, chunk)
    elif chunk_type == "tool_call":
        snapshots._flush_thinking(turn)
        turn.round_block = None
        _tc_evt = build_tool_call_event(chunk, turn.chat_id, turn.tool_calls_log)
        turn.segments.add_tools(turn.tool_calls_log)
        turn.draft.touch_card(chunk.get("tool_id"))
        await turn.emit(_tc_evt)
        # No write of its own: the model response that made this call follows
        # it as a model_step, and that step's write carries the card too —
        # before the tool runs.
    elif chunk_type == "tool_call_start":
        snapshots._flush_thinking(turn)
        turn.round_block = None
        await turn.emit(build_tool_call_start_event(chunk, turn.chat_id))
    elif chunk_type == "tool_call_delta":
        await turn.emit(build_tool_call_delta_event(chunk, turn.chat_id))
    elif chunk_type == "tool_progress":
        # Live status for a running tool card; the result supersedes it, so it is not persisted.
        await turn.emit({**chunk, "chat_id": turn.chat_id})
    elif chunk_type == "tool_result":
        step = chunk.get("model_step")
        if isinstance(step, dict):
            await _record_step(turn, step)
        _tr_evt = build_tool_result_event(chunk, turn.chat_id, turn.tool_calls_log)
        turn.segments.add_tools(turn.tool_calls_log)
        turn.draft.touch_card(chunk.get("tool_id"))
        if isinstance(step, dict):
            # A producer that carries the canonical result on this event: the
            # step and its card are durable, together, before it goes out.
            await _persist_tool_result(turn)
        # Otherwise the result step was the barrier (it precedes this event)
        # and the settled card goes with the next write — at the latest when
        # the next model round starts.
        await turn.emit(_tr_evt)
    elif chunk_type == "model_step":
        step = chunk.get("step")
        if isinstance(step, dict):
            await _record_step(turn, step)
            if step.get("kind") == "tool_result":
                # The canonical result is durable before the event that
                # announces it (or, for plan tools, the plan bar) goes out.
                await _persist_tool_result(turn)
            elif _opens_tool_calls(step):
                # The calls, their cards and the text before them are on record
                # before the tools run. Steps that open no call (hook context,
                # a final answer) ride along with the next write.
                await snapshots._flush_inflight(turn)
    elif chunk_type == "compaction_progress":
        turn.segments.add_compaction(chunk)
        turn.draft.mark_text()
        await turn.emit(chunk)
    elif chunk_type == "context_usage":
        await turn.emit({**chunk, "chat_id": turn.chat_id})
    elif chunk_type in ("heartbeat", "model_progress"):
        return
    elif chunk_type == "tool_pending":
        pending_event = {
            "type": "tool_pending",
            "chat_id": turn.chat_id,
            "reason": chunk.get("reason", "llm_buffering"),
        }
        if chunk.get("scope"):
            pending_event["scope"] = chunk["scope"]
        await turn.emit(pending_event)
    elif chunk_type == "subagent_event":
        try:
            parent_tool_id = str(chunk.get("parent_tool_id", "") or "")
            # Only a changed card is re-serialized at the next write.
            if attach_subagent_step(turn.tool_calls_log, parent_tool_id, chunk):
                turn.draft.touch_card(parent_tool_id)
        except Exception:
            logger.debug("attach_subagent_step failed (ignored)", exc_info=True)
        chunk["chat_id"] = turn.chat_id
        await turn.emit(bound_result_for_display(chunk)[0])
    elif chunk_type in ("file_confirm", "design_pick", "user_question", "user_question_resolved"):
        await turn.emit(build_interaction_event(chunk_type, chunk, turn.chat_id))
    elif chunk_type == "plan_update":
        await turn.emit(
            {
                "type": "plan_update",
                "chat_id": turn.chat_id,
                "title": chunk.get("title", ""),
                "steps": chunk.get("steps", []),
            }
        )
    elif chunk_type in {
        "ontology_activation",
        "ontology_gate",
        "ontology_review",
        "ontology_repair",
        "ontology_revision",
        "ontology_revision_thinking",
    }:
        ontology_event = dict(chunk)
        ontology_event["chat_id"] = turn.chat_id
        await turn.emit(bound_result_for_display(ontology_event)[0])
    elif chunk_type == "meta":
        await completion.complete_turn(turn, chunk)
