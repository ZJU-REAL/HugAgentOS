"""Review a finished answer against the active ontology and stream its repair."""

from __future__ import annotations

import asyncio
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, Optional

import core.agent.turn.answer_review.evidence as ontology_evidence
import core.agent.turn.answer_review.repair as ontology_repair
from core.agent.turn.state import Turn
from core.agent.turn.wrap_up import turn_resources
from core.foundation.infra.concurrency.background import cancel_and_join
from core.ontology.review import output_review_state


async def review_turn_answer(turn: Turn) -> AsyncIterator[Dict[str, Any]]:
    """Flush pending ontology events and run the optional ontology output review + repair loop."""
    for event in turn.take_ontology_events():
        yield event

    owner = ontology_evidence.ontology_review_owner(turn.ontology_runtime, turn.context)
    if not (
        turn.full_response
        and output_review_state.claim_output_review(turn.ontology_runtime, owner=owner)
    ):
        return
    turn.review_owner = owner
    yield _review_event(turn, "started")

    repair_events: asyncio.Queue[Optional[Dict[str, Any]]] = asyncio.Queue()
    turn.review_task = task = asyncio.create_task(_review(turn, repair_events.put))
    # The review awaits every repair event it queues, so its end marker comes last.
    task.add_done_callback(lambda _task: repair_events.put_nowait(None))
    try:
        while (repair_event := await repair_events.get()) is not None:
            yield repair_event
        review = await task
    except (asyncio.CancelledError, GeneratorExit):
        await cancel_and_join(task)
        output_review_state.release_output_review(turn.ontology_runtime, owner=owner)
        await turn_resources.close_turn(turn)
        raise
    except Exception as exc:  # noqa: BLE001
        if not task.done():
            task.cancel()
        review = ontology_evidence.ontology_review_failure_result(turn.full_response, exc)

    output_review_state.complete_output_review(
        turn.ontology_runtime,
        owner=owner,
        verdict=str(review.get("verdict") or "unknown"),
        attempts=int(review.get("attempts") or 1),
    )
    summary = _review_summary(review)
    turn.ontology_runtime.setdefault("output_review", {}).update(summary)
    yield _review_event(turn, "completed", verdict=review["verdict"], **summary)


async def _review(
    turn: Turn, publish: Callable[[Dict[str, Any]], Awaitable[None]]
) -> Dict[str, Any]:
    # Not part of the Community Edition, where a review is never claimed.
    from core.ontology.review.reviewer import review_ontology_output

    agent = turn.streaming_agent

    async def repair(payload: Dict[str, Any]) -> str:
        # The usage panel keeps showing the answer's own context, not the repair's.
        answer_usage = agent.get_context_usage(await agent.aget_usage())
        try:
            return await ontology_repair.run_ontology_repair_round(turn, payload, publish)
        finally:
            agent.restore_context_usage(answer_usage)

    return await review_ontology_output(
        task=turn.user_message,
        answer=turn.full_response,
        runtime=turn.ontology_runtime,
        trace=turn.ontology_trace,
        citations=turn.all_citations,
        user_id=str(turn.context.get("user_id", "")),
        chat_id=turn.context.get("chat_id"),
        model_name=str(turn.context.get("model_name", "") or "") or None,
        model_provider_id=str(turn.context.get("model_provider_id", "") or "") or None,
        remediate=repair,
    )


def _review_event(turn: Turn, status: str, **details: Any) -> Dict[str, Any]:
    return {
        "type": "ontology_review",
        "status": status,
        "level": turn.ontology_runtime.get("review_level", "checkpoint"),
        **details,
        **ontology_evidence.ontology_review_event_context(turn.ontology_runtime),
    }


def _review_summary(review: Dict[str, Any]) -> Dict[str, Any]:
    return {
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
