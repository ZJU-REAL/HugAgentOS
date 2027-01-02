"""Run a turn's prepared agent and translate its output into chat workflow events."""

from __future__ import annotations

import asyncio
from typing import Any, AsyncIterator

import core.agent.turn.answer_review.evidence as ontology_evidence
import core.agent.turn.preparation.skills as skills
import core.agent.turn.streaming.tool_payloads as tool_payloads
import core.chat.plans.progress as plan_progress
import core.foundation.config.display_names as display_names
from core.agent.citations import allocator
from core.agent.constants import PLAN_TOOLS
from core.agent.turn.state import Turn
from core.agent.turn.streaming.events import in_subagent_log_scope, synthesize_missing_tool_call
from core.capabilities.constants import SKILL_MD_NAME
from core.chat.constants import FAST_EMIT_TOOLS
from core.foundation.db.threads import run_db


def _resolve_call_subagent_name(turn: Turn, safe_args: dict[str, Any]) -> str:
    if not turn.visible_subagents:
        return ""
    sa_id = safe_args.get("agent_id", "") if safe_args else ""
    if sa_id:
        for sa in turn.visible_subagents:
            if sa.get("agent_id") == sa_id:
                return sa.get("name", "")
    if turn.mentioned_ids:
        for sa in turn.visible_subagents:
            if sa.get("agent_id") in turn.mentioned_ids:
                return sa.get("name", "")
    return ""


def _tool_call_event(turn: Turn, payload: dict[str, Any]) -> dict[str, Any] | None:
    """Record one tool call on the turn; return its event, or None when nothing new shows."""
    tool_name = payload.get("name", "unknown")
    tool_id = payload.get("id", "")
    tool_args = payload.get("args", {})

    if turn.is_main and tool_name in PLAN_TOOLS:
        return None
    # Fast-emit tools are re-emitted with their updated args.
    if (
        tool_id
        and tool_id in turn.displayed_tools
        and not (tool_name in FAST_EMIT_TOOLS and tool_args)
    ):
        return None
    if not tool_payloads.tool_args_ready(tool_name, tool_args):
        return None
    if tool_id:
        turn.displayed_tools.add(tool_id)

    safe_args = tool_args if isinstance(tool_args, dict) else {}
    file_path = str(safe_args.get("file_path", ""))
    is_skill_load = tool_name == "view_text_file" and SKILL_MD_NAME in file_path
    if is_skill_load and tool_id:
        turn.skill_load_ids.add(tool_id)
        if skill_id := skills.extract_skill_id_from_path(file_path):
            turn.skill_id_by_tool_id[tool_id] = skill_id
    elif tool_name in ("view_text_file", "Read") and tool_id and isinstance(tool_args, dict):
        turn.view_text_file_args[tool_id] = tool_args
    turn.ontology_trace.append(
        {
            "type": "tool_call",
            "tool_id": tool_id,
            "tool_name": tool_name,
            "input": ontology_evidence.bounded_trace_value(safe_args),
        }
    )
    subagent_name = (
        _resolve_call_subagent_name(turn, safe_args)
        if turn.is_main and tool_name == "call_subagent"
        else ""
    )
    return {
        "type": "tool_call",
        "tool_name": "load_skill" if is_skill_load else tool_name,
        "tool_display_name": (
            "加载技能" if is_skill_load else display_names.tool_display_name(tool_name)
        ),
        "tool_args": safe_args,
        "input": safe_args,
        "tool_id": tool_id,
        **({"subagent_name": subagent_name} if subagent_name else {}),
    }


async def _plan_events(turn: Turn, tool_name: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    """A plan tool shows as the plan it produced, not as a tool card."""
    plan = (payload.get("metadata") or {}).get("plan")
    if payload.get("status") != "success" or not isinstance(plan, dict) or not plan:
        return []
    turn.last_plan = plan
    turn.plan_wrapped_up = tool_name == "wrap_up"
    await run_db(plan_progress.save_plan_progress, str(turn.context.get("chat_id") or ""), plan)
    return [{"type": "plan_update", **plan}]


async def _shown_result(
    turn: Turn, tool_name: str, tool_id: str, content: Any, *, is_skill_load: bool
) -> Any:
    """The tool's result in the shape its card displays."""
    result = ontology_evidence.parse_tool_result_value(content or "")
    if is_skill_load:
        skill_id = turn.skill_id_by_tool_id.get(tool_id, "") or skills.extract_skill_id_from_path(
            str(content)
        )
        return await asyncio.to_thread(tool_payloads.build_skill_load_payload, skill_id)
    if tool_name == "view_text_file":
        args = turn.view_text_file_args.get(tool_id, {})
        return tool_payloads.build_view_text_file_payload(args, content)
    if tool_name == "Read":
        args = turn.view_text_file_args.get(tool_id, {})
        return tool_payloads.build_read_tool_payload(args, result)
    if tool_name == "read_artifact":
        return tool_payloads.build_read_artifact_payload(result)
    return result


def _queried(result: Any) -> str:
    data = result.get("result") if isinstance(result, dict) else None
    return data.get("query", data.get("question", "")) if isinstance(data, dict) else ""


def _answering_subagent(result: Any) -> str:
    """The name a sub-agent signs its result with, as ``【name】``."""
    text = str(result.get("result", "")) if isinstance(result, dict) else str(result)
    return text.split("【", 1)[1].split("】", 1)[0] if "【" in text and "】" in text else ""


async def _tool_result_events(turn: Turn, payload: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """Record one tool result on the turn and yield the events that show it."""
    tool_name = payload.get("name", "unknown")
    tool_id = payload.get("id", "")
    if turn.is_main and tool_name in PLAN_TOOLS:
        for event in await _plan_events(turn, tool_name, payload):
            yield event
        return

    content = payload.get("content", "")
    is_skill_load = bool(tool_id and tool_id in turn.skill_load_ids) or (
        tool_name == "view_text_file" and SKILL_MD_NAME in str(content)
    )
    if is_skill_load:
        turn.skill_count += 1
        tool_name = "load_skill"
    else:
        turn.tool_count += 1

    missing_call = synthesize_missing_tool_call(tool_id, tool_name, turn.displayed_tools)
    if missing_call is not None:
        turn.ontology_trace.append(
            {"type": "tool_call", "tool_id": tool_id, "tool_name": tool_name, "input": {}}
        )
        yield missing_call

    result = await _shown_result(turn, tool_name, tool_id, content, is_skill_load=is_skill_load)
    query = _queried(result)
    citations = allocator.collect_citation_dicts(tool_id, turn.anchor_allocator)
    turn.all_citations.extend(citations)
    turn.ontology_trace.append(
        {
            "type": "tool_result",
            "tool_id": tool_id,
            "tool_name": tool_name,
            "result": ontology_evidence.bounded_trace_value(result),
            "citations": citations,
        }
    )
    subagent_name = (
        _answering_subagent(result) if turn.is_main and tool_name == "call_subagent" else ""
    )
    yield {
        "type": "tool_result",
        "tool_name": tool_name,
        "tool_args": {"query": query} if query else {},
        "result": result,
        "tool_id": tool_id,
        "citations": citations,
        "status": payload.get("status", "success"),
        "model_step": payload.get("model_step"),
        **({"subagent_name": subagent_name} if subagent_name else {}),
    }


def _call_progress_event(event_type: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """A tool call that opened, or more of its arguments; plan tools show neither."""
    tool_name = payload.get("name", "unknown")
    if tool_name in PLAN_TOOLS:
        return None
    tool_id = payload.get("id", "")
    if event_type == "tool_call_start":
        return {
            "type": event_type,
            "tool_name": tool_name,
            "tool_display_name": display_names.tool_display_name(tool_name),
            "tool_id": tool_id,
        }
    if not (delta := payload.get("delta")):
        return None
    return {
        "type": event_type,
        "tool_name": tool_name,
        "tool_id": tool_id,
        "arguments_delta": delta,
    }


def _subagent_event(turn: Turn, payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("sub_type") == "progress":
        return {"type": "model_progress"}
    citations = ontology_evidence.capture_nested_ontology_evidence(
        payload, turn.ontology_trace, turn.all_citations, turn.anchor_allocator
    )
    return {
        "type": "subagent_event",
        **payload,
        **({"citations": citations} if citations else {}),
    }


# Shown to the client exactly as the agent stream reports them.
_FORWARDED = frozenset(
    {
        "vision_progress",
        "steer_applied",
        "context_usage",
        "tool_pending",
        "tool_progress",
        "file_confirm",
        "design_pick",
        "user_question",
        "user_question_resolved",
        "heartbeat",
        "model_progress",
    }
)


def _single_event(turn: Turn, event_type: str, payload: Any) -> dict[str, Any] | None:
    """The one chat event that shows an agent event, or None when it shows nothing."""
    if event_type == "text_delta":
        turn.full_response += payload
        return {"type": "content", "event": "ai_message", "delta": payload}
    if event_type == "thinking_delta":
        return {"type": "thinking", "delta": payload}
    if event_type == "model_step":
        return {"type": "model_step", "step": payload}
    if event_type == "model_call_start":
        return {"type": "model_dispatch"}
    if event_type in _FORWARDED:
        return {"type": event_type, **(payload or {})}
    if event_type in ("tool_call_start", "tool_call_delta"):
        return _call_progress_event(event_type, payload)
    if event_type == "tool_call":
        return _tool_call_event(turn, payload)
    if event_type == "subagent_event":
        return _subagent_event(turn, payload or {})
    if event_type == "error":
        raise payload if isinstance(payload, BaseException) else RuntimeError(str(payload))
    return None


async def stream_turn(turn: Turn) -> AsyncIterator[dict[str, Any]]:
    """Run the prepared agent on the turn's messages and yield its output as chat events.

    The agent itself stays usable afterwards: an ontology repair continues it.
    """
    # Project initialization is a server-expanded command. The DB row
    # deliberately remains /init; only the live model input is expanded.
    options = (
        {"effective_user_message": turn.user_message}
        if turn.is_main and turn.context.get("project_init")
        else {}
    )
    turn.stream = turn.streaming_agent.stream(turn.session_messages, turn.context, **options)
    try:
        async for event_type, payload in in_subagent_log_scope(turn.stream, turn.subagent_log_id):
            state_runtime = getattr(turn.streaming_agent.agent.state, "ontology_runtime", None)
            if isinstance(state_runtime, dict):
                turn.ontology_runtime = turn.context["ontology_runtime"] = state_runtime
            for ontology_event in turn.take_ontology_events():
                yield ontology_event

            if event_type == "tool_result":
                async for result_event in _tool_result_events(turn, payload):
                    yield result_event
            elif (event := _single_event(turn, event_type, payload)) is not None:
                yield event
    finally:
        await turn.stream.aclose()
