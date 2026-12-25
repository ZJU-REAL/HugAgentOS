"""Commit successful chat output within the run journal transaction."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import core.chat.runtime.compaction as compaction
import core.agent_runtime.evaluation_gating as evaluation_gating
import core.chat.runtime.followups as followups
import core.chat.runtime.handoff as handoff
import core.chat.service as services_ChatService_module
from core.chat.context import now_iso
from core.chat import evaluation_gate
from core.chat.mode_router import route_metadata
from core.infra.logging import get_logger
from core.llm.runtime import workspace as _workspace_mod
from core.files.artifacts.service import persist_artifacts as _persist_artifacts


from core.chat.runtime import snapshots
from core.chat.constants import EVALUATION_GATE_PENDING_KEY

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


def _settle_outcome(turn, chunk) -> _Outcome:
    # Strict workspace gate: the pinned list is the sole source of
    # user-visible artifacts (see core/llm/runtime/workspace.py).
    pinned = _workspace_mod.get_pinned()
    files = _workspace_mod.get_pinned_file_ids()
    usage = chunk.get("usage") or None
    context_usage = chunk.get("context_usage") or None
    manual = bool(chunk.get("manual_compaction"))
    compaction_pending = not manual and compaction._should_schedule_compaction(
        model_name=turn.model_name,
        usage=usage,
        budget_inputs=turn.compaction_budget_inputs,
    )
    # 同一个值既下发给正在看的这一页，也写进 extra_data：实时看到的耗时与刷新后
    # 从历史读出来的必须一致。
    duration_ms = int((time.monotonic() - turn.run_started_monotonic) * 1000)
    shared = {
        "route": chunk.get("route", "main"),
        "is_markdown": chunk.get("is_markdown", False),
        "sources": chunk.get("sources", []),
        "artifacts": pinned,
        "warnings": chunk.get("warnings", []),
        "citations": chunk.get("citations", []),
        "message_id": turn.current_message_id,
        "workspace_files": files,
        "duration_ms": duration_ms,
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
    if turn.context.get("model_provider_id"):
        extra["model_provider_id"] = turn.context.get("model_provider_id")
    route = route_metadata(turn.context)
    if route is not None:
        # 下一轮智能路由从这里读「当前模式」；刷新历史后前端也据此知道本轮走了哪个模式。
        meta["intent_route"] = extra["intent_route"] = route
    return _Outcome(
        meta=meta,
        extra=extra,
        steps=snapshots._model_steps_payload(turn),
        usage=usage,
        artifacts=pinned,
        manual_compaction=manual,
        compaction_pending=compaction_pending,
    )


def _save_snapshot(turn, outcome: _Outcome) -> None:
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
            "thinking": snapshots._thinking_payload(turn),
            "tool_calls": turn.tool_calls_log or None,
            "model_steps": outcome.steps,
            "usage": outcome.usage,
            "extra_data": outcome.extra,
            "artifacts": outcome.artifacts,
            "context": turn.context,
        },
    )


def _commit_output(db, turn, outcome: _Outcome) -> Optional[Dict[str, Any]]:
    """Store the answer in the terminal transaction; returns the queued successor run, if any."""
    # 评价判定：开关开着、运行可评价、不是人工压缩时，在完成本轮的同一次写入里打上
    # 「判定中」标记；读取侧只把带标记的回答列进 gating，派发也只看这一个结论。
    if not outcome.manual_compaction and evaluation_gate.gate_expected(db, turn.run_id):
        outcome.extra[EVALUATION_GATE_PENDING_KEY] = True
    # The row already exists (created at admission, refreshed
    # while streaming); this is the final write that also drops
    # the in-flight marker because ``extra`` never carries it.
    snapshots._upsert_assistant(
        services_ChatService_module.ChatService(db),
        turn,
        model_steps=outcome.steps,
        usage=outcome.usage,
        extra_data=outcome.extra,
        invalidate_mid_turn_checkpoint=outcome.compaction_pending,
    )
    # Build a ProjectScope from the workflow context and pass it
    # explicitly so pinned files keep their project ownership.
    from core.projects.edition import project_scope_from_context

    _persist_artifacts(
        db,
        turn.user_id,
        turn.chat_id,
        outcome.artifacts,
        scope=project_scope_from_context(turn.context),
        commit=False,
    )
    return handoff._commit_queued_handoff_in_session(
        db,
        source_run_id=turn.run_id,
        chat_id=turn.chat_id,
        user_id=turn.user_id,
        context=turn.context,
        model_name=turn.model_name,
    )


def _complete_run(turn, outcome: _Outcome) -> tuple[bool, Optional[Dict[str, Any]]]:
    """Finish the run with its output in one transaction: (committed, queued successor run)."""
    successor: Dict[str, Any] = {}

    def commit(db) -> None:
        successor.update(_commit_output(db, turn, outcome) or {})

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
    return completed, successor or None


async def _start_successor(turn, successor: Dict[str, Any]) -> None:
    handoff._schedule_queued_handoff(successor, chat_id=turn.chat_id, user_id=turn.user_id)
    await turn.emit(
        handoff._queued_run_started_event(turn.run_id, turn.chat_id, successor), terminal=True
    )


def _spawn_after_turn(turn, outcome: _Outcome) -> None:
    """Background work of a committed turn. None of it holds the stream open."""
    if not outcome.manual_compaction:
        followups._spawn_followup_task(
            run_id=turn.run_id,
            chat_id=turn.chat_id,
            user_msg=turn.latest_user_message,
            response=turn.full_response,
            msg_id=turn.current_message_id,
        )
    if outcome.extra.get(EVALUATION_GATE_PENDING_KEY):
        # 评价判定：问一次轻量模型这条回答要不要请用户评价；只派发，不等结果。
        evaluation_gating.spawn(
            run_id=turn.run_id,
            chat_id=turn.chat_id,
            message_id=turn.current_message_id,
            provider_id=str(turn.context.get("model_provider_id") or ""),
        )
    # End-of-turn compaction: when real token usage crosses the
    # threshold → generate a summary checkpoint in the background;
    # doesn't block stream close, and failures don't affect the main
    # conversation.
    compaction._spawn_compaction_task(
        run_id=turn.run_id,
        chat_id=turn.chat_id,
        model_name=turn.model_name,
        usage=outcome.usage,
        budget_inputs=turn.compaction_budget_inputs,
        should_schedule=outcome.compaction_pending,
        message_id=turn.current_message_id,
    )


async def complete_turn(turn, chunk):
    snapshots._flush_thinking(turn)
    internal_budget = chunk.get("_compaction_budget_inputs")
    if isinstance(internal_budget, dict):
        turn.compaction_budget_inputs = dict(internal_budget)
    outcome = _settle_outcome(turn, chunk)
    turn.metadata = outcome.meta
    await turn.emit(turn.metadata)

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
