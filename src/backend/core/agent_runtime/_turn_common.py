"""Shared turn lifecycle helpers for direct and main agent runners."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, AsyncIterator, Callable, Dict, List, Optional

import core.agent_runtime.budget as budget
import core.agent_runtime.integrations.evolution as evolution
import core.agent_runtime.integrations.memory_budget as memory_budget
import core.agent_runtime.integrations.memory_identity as memory_identity
import core.agent_runtime.integrations.memory_session as memory_session
import core.agent_runtime.integrations.ontology_evidence as ontology_evidence
import core.agent_runtime.integrations.ontology_repair as ontology_repair
import core.agent_runtime.targets as targets
import core.chat.message_parser as message_parser
from core.agent_runtime import turn_resources
from core.infra.task_lifecycle import cancel_and_join
from core.llm.citations import allocator
from core.llm.factory.turn_inputs import TurnInputs
from core.ontology import output_review_state

logger = logging.getLogger(__name__)


def shared_executor_kwargs(turn: Any) -> Dict[str, Any]:
    """The ``create_agent_executor`` arguments main and direct turns read alike from the context.

    ``chat_id`` keys the user-bound persistent sandbox that mounts the user's
    lark/dws/email credentials; without it those CLIs report "not configured".
    """
    ctx = turn.context
    return {
        "agent_spec": None,
        "current_user_id": str(ctx.get("user_id", "")),
        "reranker_enabled": bool(ctx.get("reranker_enabled", False)),
        "model_name": str(ctx.get("model_name", "")),
        "model_provider_id": str(ctx.get("model_provider_id", "") or ""),
        "chat_mode": str(ctx.get("chat_mode", "") or ""),
        "memory_enabled": turn.memory_enabled,
        "approval_mode": targets._approval_mode(ctx),
        "required_skill_id": str(ctx.get("skill_id") or "") or None,
        "required_skill_name": str(ctx.get("skill_name") or "") or None,
        "required_plugin_id": str(ctx.get("plugin_id") or "") or None,
        "required_plugin_name": str(ctx.get("plugin_name") or "") or None,
        "required_plugin_skill_ids": ctx.get("plugin_skill_ids"),
        "required_plugin_mcp_ids": ctx.get("plugin_mcp_ids"),
        "chat_id": ctx.get("chat_id"),
        "sandbox_session_id": ctx.get("sandbox_session_id"),
        "run_id": str(ctx.get("run_id") or "") or None,
        "journal_owner": str(ctx.get("journal_owner") or "") or None,
        "workspace_id": turn.memory_workspace_id,
        "project_ctx": targets._extract_project_ctx(ctx),
        "channel_origin": ctx.get("channel_origin"),
        "automation_run": bool(ctx.get("automation_run")),
        "ontology_runtime": ctx.get("ontology_runtime"),
    }


async def init_turn_memory_and_state(
    turn: Any,
    *,
    user_message: str,
    turn_inputs: TurnInputs,
    log_tag: str,
    extra_log: str = "",
    ontology_runtime: Optional[Dict[str, Any]] = None,
) -> tuple[Any, str, bool]:
    """Initialize session memory, anchor allocator, and per-turn tracking fields."""
    turn.memory_user_id = str(turn.context.get("user_id", ""))
    turn.memory_workspace_id = str(turn.context.get("workspace_id", "") or "default")
    mem0_chat_id = turn.context.get("chat_id") or turn.context.get("conversation_id")
    turn.memory_enabled = bool(turn.context.get("memory_enabled", False))
    mem0_write_enabled = bool(turn.context.get("memory_write_enabled", False))
    mem0_scope_user_id = str(turn.context.get("memory_scope_user_id", "") or turn.memory_user_id)
    logger.info(
        "[%s] user=%s scope=%s ws=%s%s enabled=%s write=%s",
        log_tag,
        turn.memory_user_id,
        mem0_scope_user_id,
        turn.memory_workspace_id,
        extra_log,
        turn.memory_enabled,
        mem0_write_enabled,
    )

    async def open_memory():
        return await memory_session.open_session_memory(
            chat_id=mem0_chat_id,
            scope_user_id=mem0_scope_user_id,
            workspace_id=turn.memory_workspace_id,
            user_message=user_message,
            memory_enabled=turn.memory_enabled,
            budget_ms=await memory_budget.memory_budget_ms(turn.context, turn_inputs),
        )

    turn.session_memory, anchor_start = await asyncio.gather(
        open_memory(),
        asyncio.to_thread(
            allocator.anchor_start_for_chat, str(turn.context.get("chat_id") or "") or None
        ),
    )

    turn.full_response = ""
    turn.displayed_tools = set()
    turn.all_citations = []
    if ontology_runtime is not None:
        turn.ontology_runtime = ontology_runtime
    turn.ontology_event_cursor = 0
    turn.ontology_trace = []
    turn.anchor_allocator = allocator.AnchorAllocator(anchor_start)
    return mem0_chat_id, mem0_scope_user_id, mem0_write_enabled


async def inject_turn_session_blocks(turn: Any, *, skip_identity: bool) -> None:
    """Inject frozen user-identity and session-memory blocks into ``turn.session_messages``."""

    async def identity() -> str:
        return (
            ""
            if skip_identity
            else await memory_identity.build_user_identity_block(turn.memory_user_id)
        )

    identity_block, memory_block = await asyncio.gather(
        identity(), memory_session.resolve_session_memory(turn.session_memory)
    )
    turn.session_messages = await memory_session.inject_session_blocks(
        turn.session_messages, identity_block=identity_block, memory_block=memory_block
    )


def init_stream_tracking(turn: Any) -> None:
    """Initialize per-stream tool/skill tracking dictionaries."""
    turn.skill_load_ids = set()
    turn.skill_id_by_tool_id = {}
    turn.view_text_file_args = {}


async def run_ontology_review_phase(
    turn: Any,
    *,
    user_message: str,
    subagent_log_id: Optional[str] = None,
    on_repair_tools: Optional[Callable[[int], None]] = None,
) -> AsyncIterator[Dict[str, Any]]:
    """Flush pending ontology events and run the optional ontology output review + repair loop."""
    pending_ontology_events = turn.ontology_runtime.get("runtime_events", [])[
        turn.ontology_event_cursor :
    ]
    for ontology_event in pending_ontology_events:
        yield dict(ontology_event)
    turn.ontology_event_cursor += len(pending_ontology_events)

    owner_id = ontology_evidence._ontology_review_owner(turn.ontology_runtime, turn.context)
    if not (
        turn.full_response
        and output_review_state.claim_output_review(turn.ontology_runtime, owner=owner_id)
    ):
        return

    turn.review_owner = owner_id
    from core.ontology.reviewer import review_ontology_output

    yield {
        "type": "ontology_review",
        "status": "started",
        "level": turn.ontology_runtime.get("review_level", "checkpoint"),
        **ontology_evidence._ontology_review_event_context(turn.ontology_runtime),
    }
    repair_event_queue: asyncio.Queue[Optional[Dict[str, Any]]] = asyncio.Queue()

    async def _remediate(payload: Dict[str, Any]) -> str:
        primary_usage = await turn.streaming_agent.aget_usage()
        primary_context_usage = turn.streaming_agent.get_context_usage(primary_usage)
        repair_kwargs: Dict[str, Any] = {
            "streaming_agent": turn.streaming_agent,
            "context": turn.context,
            "payload": payload,
            "runtime": turn.ontology_runtime,
            "trace": turn.ontology_trace,
            "citations": turn.all_citations,
            "allocator": turn.anchor_allocator,
            "event_cursor": turn.ontology_event_cursor,
            "event_sink": repair_event_queue.put,
        }
        if subagent_log_id is not None:
            repair_kwargs["subagent_log_id"] = subagent_log_id
        try:
            repaired, _, cursor, tool_count = await ontology_repair._run_ontology_repair_round(
                **repair_kwargs
            )
        finally:
            turn.streaming_agent.restore_context_usage(primary_context_usage)
        turn.ontology_event_cursor = cursor
        if on_repair_tools is not None:
            on_repair_tools(tool_count)
        return repaired

    turn.review_task = review_task = asyncio.create_task(
        review_ontology_output(
            task=user_message,
            answer=turn.full_response,
            runtime=turn.ontology_runtime,
            trace=turn.ontology_trace,
            citations=turn.all_citations,
            user_id=str(turn.context.get("user_id", "")),
            chat_id=turn.context.get("chat_id"),
            model_name=str(turn.context.get("model_name", "") or "") or None,
            model_provider_id=str(turn.context.get("model_provider_id", "") or "") or None,
            remediate=_remediate,
        )
    )
    # The review awaits every repair event it queues, so its end marker comes last.
    review_task.add_done_callback(lambda _task: repair_event_queue.put_nowait(None))
    try:
        while (repair_event := await repair_event_queue.get()) is not None:
            yield repair_event
        review = await review_task
    except (asyncio.CancelledError, GeneratorExit):
        await cancel_and_join(review_task)
        output_review_state.release_output_review(turn.ontology_runtime, owner=owner_id)
        await turn_resources.close_turn(turn)
        raise
    except Exception as exc:  # noqa: BLE001
        if not review_task.done():
            review_task.cancel()
        review = ontology_evidence._ontology_review_failure_result(turn.full_response, exc)

    output_review_state.complete_output_review(
        turn.ontology_runtime,
        owner=owner_id,
        verdict=str(review.get("verdict") or "unknown"),
        attempts=int(review.get("attempts") or 1),
    )
    summary = {
        "revised": bool(review.get("revised")),
        "annotated": bool(review.get("annotated")),
        "repair_attempts": int(review.get("repair_attempts") or 0),
        "violations": review.get("violations") or [],
        "affected_claims": review.get("affected_claims") or [],
        "evidence": review.get("evidence") or [],
        "feedback": review.get("feedback") or [],
        "manual_review": review.get("manual_review") or {},
        "candidate_answer": review.get("answer") if review.get("revised") else "",
        "new_tools": review.get("new_tools") or [],
        "new_citation_count": int(review.get("new_citation_count") or 0),
        "latency_ms": review.get("latency_ms"),
    }
    turn.ontology_runtime.setdefault("output_review", {}).update(summary)
    yield {
        "type": "ontology_review",
        "status": "completed",
        "level": turn.ontology_runtime.get("review_level", "checkpoint"),
        "verdict": review["verdict"],
        **summary,
        **ontology_evidence._ontology_review_event_context(turn.ontology_runtime),
    }


def build_meta_event(
    turn: Any,
    *,
    route: str,
    warnings: List[str],
    usage: Any,
    context_usage: Any,
    mem0_write_enabled: bool,
) -> Dict[str, Any]:
    """Build the final ``meta`` event emitted at the end of a turn."""
    return {
        "type": "meta",
        "route": route,
        "is_markdown": message_parser.looks_markdown(turn.full_response),
        "sources": message_parser.resolve_sources_conflict([]),
        "artifacts": [],
        "warnings": warnings,
        "citations": turn.all_citations,
        "usage": usage,
        "context_usage": context_usage,
        "_compaction_budget_inputs": budget._compaction_budget_inputs(turn.agent, turn.ctx_window),
        "ontology_governance": ontology_evidence._ontology_governance_summary(
            turn.ontology_runtime
        ),
        "evolution_pending": evolution._evolution_pending_marker(turn.context, mem0_write_enabled),
    }


async def teardown_turn_resources(turn: Any, *, direct_stream: Any = None) -> None:
    """Cancel any lingering review task, release ontology review ownership, and close turn resources."""
    if turn.review_task is not None:
        await cancel_and_join(turn.review_task)
    if turn.review_owner is not None:
        output_review_state.release_output_review(turn.ontology_runtime, owner=turn.review_owner)
    if direct_stream is not None:
        await direct_stream.aclose()
    await turn_resources.close_turn(turn)
