"""End a turn whose workflow finished: publish its facts, commit the answer, close the log.

The workflow's last chunk (``meta``) brings :func:`complete_turn`, which does all of it but
the terminal marker; :func:`close_stream` writes that once the workflow has returned.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from core.runs import control
from core.agent.loop import pinned_files
from core.chat.compaction import post_turn
from core.chat.constants import EVALUATION_GATE_PENDING_KEY
from core.chat.context import now_iso
from core.chat.evaluation import gate, gating
from core.chat.service import ChatService
from core.chat.suggestions import after_turn
from core.chat.worker.ending import handoff
from core.chat.worker.ending.failure import pause_for_tool_outcome
from core.chat.worker.reply import saving
from core.chat.worker.turn_state import TurnState
from core.foundation.db.threads import run_db
from core.foundation.infra.logging import get_logger
from core.runs import constants as run_constants
from core.workspace.files.artifacts.service import persist_artifacts
from core.workspace.projects.edition import project_scope_from_context

logger = get_logger(__name__)


@dataclass
class _Outcome:
    """What a finished workflow left to publish and store, settled once from its meta chunk."""

    meta: Dict[str, Any]  # The ``meta`` event sent to whoever is watching.
    extra: Dict[str, Any]  # The same facts as stored in the message's ``extra_data``.
    steps: Optional[List[Dict[str, Any]]]
    usage: Optional[Dict[str, Any]]
    artifacts: List[Dict[str, Any]]
    manual_compaction: bool
    compaction_pending: bool


async def complete_turn(turn: TurnState, chunk: Dict[str, Any]) -> None:
    saving.flush_thinking(turn)
    internal_budget = chunk.get("_compaction_budget_inputs")
    if isinstance(internal_budget, dict):
        turn.compaction_budget_inputs = dict(internal_budget)
    outcome = _settle_outcome(turn, chunk)
    await turn.emit(outcome.meta)

    # Both writes stay off the event loop: the whole turn is serialised, and the commit can
    # wait on a row lock, where a blocked loop could not run the coroutine holding the
    # conflicting transaction and the whole process would deadlock. The workflow is parked
    # on this meta frame, so nothing changes the turn while the threads read it.
    await asyncio.to_thread(_save_snapshot, turn, outcome)
    completed, successor = await asyncio.to_thread(_complete_run, turn, outcome)
    if not completed:
        logger.warning(
            "chat_run_terminal_cas_lost",
            run_id=turn.run_id,
            owner=turn.owner,
        )
        turn.stopped = True
        return

    # The DB lease has intentionally ended. Stop the heartbeat
    # before scheduling the handoff and projecting terminal events;
    # otherwise its next renew would interpret normal completion as
    # lease loss and cancel this coroutine mid-handoff.
    turn.lease_task.cancel()
    if successor:
        await _start_successor(turn, successor)
    _spawn_after_turn(turn, outcome)


def _settle_outcome(turn: TurnState, chunk: Dict[str, Any]) -> _Outcome:
    # Strict workspace gate: the pinned list is the sole source of
    # user-visible artifacts (see core/agent/loop/pinned_files.py).
    pinned = pinned_files.get_pinned()
    files = pinned_files.get_pinned_file_ids()
    usage = chunk.get("usage") or None
    context_usage = chunk.get("context_usage") or None
    manual = bool(chunk.get("manual_compaction"))
    compaction_pending = not manual and post_turn.should_schedule(
        model_name=turn.model_name,
        usage=usage,
        budget_inputs=turn.compaction_budget_inputs,
    )
    # ``shared`` 既下发给正在看的这一页，也写进 extra_data：实时看到的（比如耗时）与
    # 刷新后从历史读出来的必须一致。
    shared = {
        "route": chunk.get("route", "main"),
        "is_markdown": chunk.get("is_markdown", False),
        "sources": chunk.get("sources", []),
        "artifacts": pinned,
        "warnings": chunk.get("warnings", []),
        "citations": chunk.get("citations", []),
        "message_id": turn.current_message_id,
        "workspace_files": files,
        "duration_ms": turn.duration_ms,
    }
    meta = {
        "type": "meta",
        **shared,
        "chat_id": turn.chat_id,
        "context_usage": context_usage,
        "compaction_pending": compaction_pending,
        "ontology_governance": chunk.get("ontology_governance"),
        # Skeleton marker: settlement runs after the stream closes.
        "evolution_pending": chunk.get("evolution_pending"),
    }
    extra = {"timestamp": now_iso(), **shared, "segments": turn.segments.payload()}
    if isinstance(context_usage, dict):
        extra["context_usage"] = context_usage
    if meta["ontology_governance"]:
        extra["ontology_governance"] = meta["ontology_governance"]
    facts = saving.model_facts(turn)
    extra.update(facts)
    if "intent_route" in facts:
        meta["intent_route"] = facts["intent_route"]
    return _Outcome(
        meta=meta,
        extra=extra,
        steps=saving.stored_steps(turn),
        usage=usage,
        artifacts=pinned,
        manual_compaction=manual,
        compaction_pending=compaction_pending,
    )


def _save_snapshot(turn: TurnState, outcome: _Outcome) -> None:
    """The safe point recovery commits from, should this worker die before :func:`_commit`."""
    turn.journal.save_snapshot(
        turn.run_id,
        owner=turn.owner,
        phase="model_completed",
        safety="replayable",
        snapshot={
            "assistant_content": turn.full_response,
            "message_id": turn.current_message_id,
            "model_name": turn.model_name,
            "thinking": saving.stored_thinking(turn),
            "tool_calls": turn.tool_calls_log or None,
            "model_steps": outcome.steps,
            "usage": outcome.usage,
            "extra_data": outcome.extra,
            "artifacts": outcome.artifacts,
            "context": turn.context,
        },
    )


def _commit_output(db, turn: TurnState, outcome: _Outcome) -> Optional[handoff.QueuedSuccessor]:
    """Store the answer in the terminal transaction; returns the queued successor run, if any."""
    # 评价判定：开关开着、运行可评价、不是人工压缩时，在完成本轮的同一次写入里打上
    # 「判定中」标记；读取侧只把带标记的回答列进 gating，派发也只看这一个结论。
    if not outcome.manual_compaction and gate.gate_expected(db, turn.run_id):
        outcome.extra[EVALUATION_GATE_PENDING_KEY] = True
    # The row already exists (created at admission, refreshed
    # while streaming); this is the final write that also drops
    # the in-flight marker because ``extra`` never carries it.
    saving.upsert_assistant(
        ChatService(db),
        turn,
        model_steps=outcome.steps,
        usage=outcome.usage,
        extra_data=outcome.extra,
    )
    # Build a ProjectScope from the workflow context and pass it
    # explicitly so pinned files keep their project ownership.
    persist_artifacts(
        db,
        turn.user_id,
        turn.chat_id,
        outcome.artifacts,
        scope=project_scope_from_context(turn.context),
        commit=False,
    )
    return handoff.commit_queued_handoff_in_session(
        db,
        source_run_id=turn.run_id,
        chat_id=turn.chat_id,
        user_id=turn.user_id,
        context=turn.context,
        model_name=turn.model_name,
    )


def _complete_run(
    turn: TurnState, outcome: _Outcome
) -> tuple[bool, Optional[handoff.QueuedSuccessor]]:
    """Finish the run with its output in one transaction: (committed, queued successor run)."""
    successor: Optional[handoff.QueuedSuccessor] = None

    def commit(db) -> None:
        nonlocal successor
        successor = _commit_output(db, turn, outcome)

    completed = turn.journal.complete(
        turn.run_id,
        owner=turn.owner,
        status="completed",
        usage=outcome.usage,
        last_event_offset=turn.offsets.last,
        commit_effect=commit,
        committed_operation={
            "operation_type": "message_committed",
            "phase": "message_committed",
            "safety": "side_effect_committed",
            "payload": {"message_id": turn.current_message_id},
        },
    )
    return completed, successor


async def _start_successor(turn: TurnState, successor: handoff.QueuedSuccessor) -> None:
    turn.start_worker(successor.target, successor.turn_input, name="chat_run_handoff")
    await turn.emit(handoff.queued_run_started_event(turn.run_id, successor), terminal=True)


def _spawn_after_turn(turn: TurnState, outcome: _Outcome) -> None:
    """Background work of a committed turn. None of it holds the stream open."""
    if not outcome.manual_compaction:
        after_turn.spawn_suggestions(
            run_id=turn.run_id,
            user_msg=turn.latest_user_message,
            response=turn.full_response,
            msg_id=turn.current_message_id,
        )
    if outcome.extra.get(EVALUATION_GATE_PENDING_KEY):
        # 评价判定：问一次轻量模型这条回答要不要请用户评价；只派发，不等结果。
        gating.spawn(
            run_id=turn.run_id,
            chat_id=turn.chat_id,
            message_id=turn.current_message_id,
            provider_id=str(turn.context.get("model_provider_id") or ""),
        )
    # End-of-turn compaction: when real token usage crosses the
    # threshold → generate a summary checkpoint in the background;
    # doesn't block stream close, and failures don't affect the main
    # conversation.
    if outcome.compaction_pending:
        post_turn.spawn_prewarm(
            run_id=turn.run_id,
            chat_id=turn.chat_id,
            message_id=turn.current_message_id,
            model_name=turn.model_name,
            budget_inputs=turn.compaction_budget_inputs,
        )


async def close_stream(turn: TurnState) -> None:
    """Write the terminal marker, unless the run was stopped or paused meanwhile.

    AgentScope may absorb a tool adapter exception after ToolEffectMiddleware
    has already durably paused the run. Re-read the DB before projecting a
    normal terminal marker; otherwise allocate_event_offset correctly
    rejects the non-completed run and the outer handler overwrites
    ``needs_attention`` with ``failed``.
    """
    current = await run_db(control.get_run, turn.run_id)
    if current is not None:
        if current.status == "needs_attention":
            await pause_for_tool_outcome(
                turn, RuntimeError(current.failure_reason or "tool outcome requires recovery")
            )
            return
        if current.status in run_constants.TERMINAL_STATUSES and current.status != "completed":
            raise asyncio.CancelledError
    await turn.emit({"type": run_constants.TERMINAL_TYPE, "chat_id": turn.chat_id}, terminal=True)
