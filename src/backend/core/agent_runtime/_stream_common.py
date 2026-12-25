"""Shared event translation loop for direct and main agent streams."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, AsyncIterator, Literal

import core.agent_runtime.events as events
import core.agent_runtime.integrations.ontology_evidence as ontology_evidence
import core.agent_runtime.skills as skills
import core.chat.plan_progress as plan_progress
import core.chat.tool_payloads as tool_payloads
import core.config.display_names as display_names
from core.capabilities.constants import SKILL_MD_NAME
from core.chat.constants import FAST_EMIT_TOOLS
from core.db.threads import run_db
from core.llm.citations import allocator
from core.llm.constants import PLAN_TOOLS

logger = logging.getLogger(__name__)


def _resolve_call_subagent_name(turn: Any, safe_args: dict[str, Any]) -> str:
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


def _tool_call_event(turn: Any, payload: dict[str, Any], *, is_main: bool) -> dict[str, Any] | None:
    """Record one tool call on the turn; return its event, or None when nothing new shows."""
    tool_name = payload.get("name", "unknown")
    tool_id = payload.get("id", "")
    tool_args = payload.get("args", {})

    if is_main and tool_name in PLAN_TOOLS:
        return None
    # Fast-emit tools are re-emitted with their updated args.
    if (
        tool_id
        and tool_id in turn.displayed_tools
        and not (tool_name in FAST_EMIT_TOOLS and tool_args)
    ):
        return None
    if not tool_payloads._tool_args_ready(tool_name, tool_args):
        return None
    if tool_id:
        turn.displayed_tools.add(tool_id)

    safe_args = tool_args if isinstance(tool_args, dict) else {}
    file_path = str(safe_args.get("file_path", ""))
    is_skill_load = tool_name == "view_text_file" and SKILL_MD_NAME in file_path
    if is_skill_load and tool_id:
        turn.skill_load_ids.add(tool_id)
        if skill_id := skills._extract_skill_id_from_path(file_path):
            turn.skill_id_by_tool_id[tool_id] = skill_id
    elif tool_name in ("view_text_file", "Read") and tool_id and isinstance(tool_args, dict):
        turn.view_text_file_args[tool_id] = tool_args
    turn.ontology_trace.append(
        {
            "type": "tool_call",
            "tool_id": tool_id,
            "tool_name": tool_name,
            "input": ontology_evidence._bounded_trace_value(safe_args),
        }
    )
    subagent_name = (
        _resolve_call_subagent_name(turn, safe_args)
        if is_main and tool_name == "call_subagent"
        else ""
    )
    return {
        "type": "tool_call",
        "tool_name": "load_skill" if is_skill_load else tool_name,
        "tool_display_name": "加载技能" if is_skill_load else display_names.tool_display_name(tool_name),
        "tool_args": safe_args,
        "input": safe_args,
        "tool_id": tool_id,
        **({"subagent_name": subagent_name} if subagent_name else {}),
    }


async def _plan_events(turn: Any, tool_name: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    """A plan tool shows as the plan it produced, not as a tool card."""
    plan = (payload.get("metadata") or {}).get("plan")
    if payload.get("status") != "success" or not isinstance(plan, dict) or not plan:
        return []
    turn.last_plan = plan
    turn.plan_wrapped_up = tool_name == "wrap_up"
    await run_db(plan_progress.save_plan_progress, str(turn.context.get("chat_id") or ""), plan)
    return [{"type": "plan_update", **plan}]


async def _shown_result(
    turn: Any, tool_name: str, tool_id: str, content: Any, *, is_skill_load: bool
) -> Any:
    """The tool's result in the shape its card displays."""
    result = ontology_evidence._parse_tool_result_value(content or "")
    if is_skill_load:
        skill_id = turn.skill_id_by_tool_id.get(tool_id, "") or skills._extract_skill_id_from_path(
            str(content)
        )
        return await asyncio.to_thread(tool_payloads._build_skill_load_payload, skill_id)
    if tool_name == "view_text_file":
        args = turn.view_text_file_args.get(tool_id, {})
        return tool_payloads._build_view_text_file_payload(args, content)
    if tool_name == "Read":
        args = turn.view_text_file_args.get(tool_id, {})
        return tool_payloads._build_read_tool_payload(args, result)
    if tool_name == "read_artifact":
        return tool_payloads._build_read_artifact_payload(result)
    return result


def _queried(result: Any) -> str:
    data = result.get("result") if isinstance(result, dict) else None
    return data.get("query", data.get("question", "")) if isinstance(data, dict) else ""


def _answering_subagent(result: Any) -> str:
    """The name a sub-agent signs its result with, as ``【name】``."""
    text = str(result.get("result", "")) if isinstance(result, dict) else str(result)
    return text.split("【", 1)[1].split("】", 1)[0] if "【" in text and "】" in text else ""


async def _tool_result_events(
    turn: Any, payload: dict[str, Any], *, is_main: bool
) -> AsyncIterator[dict[str, Any]]:
    """Record one tool result on the turn and yield the events that show it."""
    tool_name = payload.get("name", "unknown")
    tool_id = payload.get("id", "")
    if is_main and tool_name in PLAN_TOOLS:
        for event in await _plan_events(turn, tool_name, payload):
            yield event
        return

    content = payload.get("content", "")
    is_skill_load = bool(tool_id and tool_id in turn.skill_load_ids) or (
        tool_name == "view_text_file" and SKILL_MD_NAME in str(content)
    )
    if is_skill_load:
        if not is_main:
            turn.direct_skill_count += 1
        tool_name = "load_skill"
    elif not is_main:
        turn.direct_tool_count += 1

    missing_call = events._synthesize_missing_tool_call(tool_id, tool_name, turn.displayed_tools)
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
            "result": ontology_evidence._bounded_trace_value(result),
            "citations": citations,
        }
    )
    subagent_name = _answering_subagent(result) if is_main and tool_name == "call_subagent" else ""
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


async def stream_turn_events(
    turn: Any,
    raw_stream: AsyncIterator[tuple[str, Any]],
    *,
    mode: Literal["direct", "main"],
) -> AsyncIterator[dict[str, Any]]:
    """Translate raw StreamingAgent events into chat workflow events."""
    is_main = mode == "main"

    async for event_type, payload in raw_stream:
        state_runtime = getattr(turn.streaming_agent.agent.state, "ontology_runtime", None)
        if isinstance(state_runtime, dict):
            turn.ontology_runtime = state_runtime
            turn.context["ontology_runtime"] = state_runtime
        pending_ontology_events = turn.ontology_runtime.get("runtime_events", [])[
            turn.ontology_event_cursor :
        ]
        for ontology_event in pending_ontology_events:
            yield dict(ontology_event)
        turn.ontology_event_cursor += len(pending_ontology_events)

        if event_type == "text_delta":
            turn.full_response += payload
            yield {"type": "content", "event": "ai_message", "delta": payload}

        elif event_type == "thinking_delta":
            yield {"type": "thinking", "delta": payload}

        elif event_type == "model_step":
            yield {"type": "model_step", "step": payload}

        elif event_type == "model_call_start":
            yield {"type": "model_dispatch"}

        elif event_type in (
            "vision_progress",
            "steer_applied",
            "context_usage",
            "tool_pending",
            "file_confirm",
            "design_pick",
            "user_question",
            "user_question_resolved",
        ):
            yield {"type": event_type, **(payload or {})}

        elif event_type == "tool_call_start":
            tool_name = payload.get("name", "unknown")
            if tool_name not in PLAN_TOOLS:
                yield {
                    "type": "tool_call_start",
                    "tool_name": tool_name,
                    "tool_display_name": display_names.tool_display_name(tool_name),
                    "tool_id": payload.get("id", ""),
                }

        elif event_type == "tool_call_delta":
            tool_name = payload.get("name", "unknown")
            if tool_name not in PLAN_TOOLS and payload.get("delta"):
                yield {
                    "type": "tool_call_delta",
                    "tool_name": tool_name,
                    "tool_id": payload.get("id", ""),
                    "arguments_delta": payload.get("delta", ""),
                }

        elif event_type == "tool_call":
            call_event = _tool_call_event(turn, payload, is_main=is_main)
            if call_event is not None:
                yield call_event

        elif event_type == "tool_progress":
            yield {"type": "tool_progress", **payload}

        elif event_type == "tool_result":
            async for result_event in _tool_result_events(turn, payload, is_main=is_main):
                yield result_event

        elif event_type in ("heartbeat", "model_progress"):
            yield {"type": event_type}

        elif event_type == "subagent_event":
            if (payload or {}).get("sub_type") == "progress":
                yield {"type": "model_progress"}
            else:
                nested_citations = ontology_evidence._capture_nested_ontology_evidence(
                    payload or {},
                    turn.ontology_trace,
                    turn.all_citations,
                    turn.anchor_allocator,
                )
                yield {
                    "type": "subagent_event",
                    **(payload or {}),
                    **({"citations": nested_citations} if nested_citations else {}),
                }

        elif event_type == "error":
            if isinstance(payload, BaseException):
                raise payload
            raise RuntimeError(str(payload))
