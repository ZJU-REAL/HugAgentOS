"""One worker round of an autonomous loop: a fresh tools-enabled agent in the loop's sandbox."""

from __future__ import annotations

import json
import time
from contextlib import aclosing
from typing import Any, Callable, Dict, Optional

from core.foundation.db.threads import run_db
from core.foundation.infra.logging import get_logger
from orchestration.loops.reviewer import EmitFn, loop_tool_result_limit

logger = get_logger(__name__)

CancelFn = Callable[[], bool]

_STREAM_CANCEL_POLL_SEC = 0.25


async def cancel_requested(is_cancelled: Optional[CancelFn]) -> bool:
    return bool(is_cancelled) and bool(await run_db(is_cancelled))


async def run_worker_iteration(
    *,
    prompt: str,
    session_id: str,
    user_id: str,
    model_name: Optional[str],
    model_provider_id: Optional[str] = None,
    worker_max_iters: int,
    enable_thinking: bool,
    chat_mode: Optional[str],
    emit: Optional[EmitFn],
    is_cancelled: Optional[CancelFn],
    project_ctx: Optional[Dict[str, Any]] = None,
    chat_id: Optional[str] = None,
    automation_run: bool = False,
    ontology_enabled: bool = False,
    ontology_runtime: Optional[Dict[str, Any]] = None,
    capability_scope: str = "",
) -> Dict[str, Any]:
    """Run a fresh tools-enabled agent bound to the persistent sandbox."""
    from core.agent.assembly import AgentRequest, create_agent_executor
    from core.agent.citations.allocator import (
        AnchorAllocator,
        attach_allocator,
        collect_citation_dicts,
    )
    from core.agent.loop.streaming.streaming_agent import StreamingAgent
    from core.agent.mcp.cleanup import close_clients
    from core.ontology.review.output_review_state import requires_output_review
    from core.workspace.sandbox.sessions.keepalive import start_session_keepalive

    agent, clients = await create_agent_executor(
        AgentRequest(
            current_user_id=user_id,
            model_name=model_name,
            model_provider_id=model_provider_id,
            sandbox_session_id=session_id,
            project_ctx=project_ctx,
            chat_id=chat_id,
            automation_run=automation_run,
            isolated=True,
            max_iters=worker_max_iters,
            ontology_runtime=ontology_runtime,
            tool_result_limit=loop_tool_result_limit(),
            capability_scope=capability_scope,
        )
    )
    sa = StreamingAgent(agent, clients)
    text, tool_calls, trace, citations = "", 0, [], []
    anchor_allocator = AnchorAllocator()
    attach_allocator(agent, anchor_allocator)
    runtime = ontology_runtime or {"enabled": False, "packs": [], "review_level": "none"}
    hold_output = requires_output_review(runtime)
    keepalive_task = start_session_keepalive(session_id)
    next_cancel_poll = 0.0
    try:
        async with aclosing(
            sa.stream(
                [{"role": "user", "content": prompt}],
                {
                    "user_id": user_id,
                    "model_name": model_name or "",
                    "enable_thinking": enable_thinking,
                    "chat_mode": (chat_mode or "").lower(),
                    "ontology_enabled": ontology_enabled,
                    "ontology_runtime": runtime,
                },
            )
        ) as stream:
            async for et, payload in stream:
                now = time.monotonic()
                if is_cancelled and now >= next_cancel_poll:
                    next_cancel_poll = now + _STREAM_CANCEL_POLL_SEC
                    if await cancel_requested(is_cancelled):
                        break
                if et == "text_delta":
                    text += payload
                    if emit and not hold_output:
                        await emit({"type": "content", "event": "ai_message", "delta": payload})
                elif et == "thinking_delta" and emit:
                    await emit({"type": "thinking", "delta": payload})
                elif et == "tool_call_start" and emit:
                    await emit(
                        {
                            "type": "tool_call_start",
                            "tool_name": payload.get("name"),
                            "tool_id": payload.get("id"),
                        }
                    )
                elif et == "tool_call_delta" and emit and payload.get("delta"):
                    await emit(
                        {
                            "type": "tool_call_delta",
                            "tool_name": payload.get("name"),
                            "tool_id": payload.get("id"),
                            "arguments_delta": payload.get("delta"),
                        }
                    )
                elif et == "tool_call":
                    tool_calls += 1
                    ev = {
                        "type": "tool_call",
                        "tool_name": payload.get("name"),
                        "tool_id": payload.get("id"),
                        "tool_args": payload.get("args"),
                    }
                    trace.append(ev)
                    if emit:
                        await emit(ev)
                elif et == "tool_result":
                    tool_id, tool_content = payload.get("id"), payload.get("content")
                    ev = {
                        "type": "tool_result",
                        "tool_name": payload.get("name"),
                        "tool_id": tool_id,
                        "result": tool_content,
                    }
                    trace.append(ev)
                    try:
                        parsed = (
                            json.loads(tool_content)
                            if isinstance(tool_content, str)
                            else tool_content
                        )
                        if isinstance(parsed, dict):
                            citations.extend(
                                collect_citation_dicts(tool_id or "", anchor_allocator)
                            )
                    except (json.JSONDecodeError, TypeError, ValueError):
                        pass
                    if emit:
                        await emit(ev)
                elif et == "tool_pending" and emit:
                    await emit({"type": "tool_pending", **(payload or {})})
                elif et == "error":
                    logger.warning("[loop] worker stream error: %s", payload)
    finally:
        keepalive_task.cancel()
        try:
            usage = await sa.aget_usage()
        finally:
            await close_clients(clients)

    if hold_output and text:
        from core.ontology.review.reviewer import review_ontology_output

        level = runtime.get("review_level", "checkpoint")
        if emit:
            await emit({"type": "ontology_review", "status": "started", "level": level})
        review = await review_ontology_output(
            task=prompt,
            answer=text,
            runtime=runtime,
            trace=trace,
            citations=citations,
            user_id=user_id,
            chat_id=chat_id,
            model_name=model_name,
            capability_scope=capability_scope,
        )
        text = review["answer"]
        if emit:
            await emit(
                {
                    "type": "ontology_review",
                    "status": "completed",
                    "level": level,
                    "verdict": review["verdict"],
                }
            )
            await emit({"type": "content", "event": "ai_message", "delta": text})
    return {"text": text, "tokens": int(usage.get("total_tokens", 0)), "tool_calls": tool_calls}
