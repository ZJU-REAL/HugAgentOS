"""Shared event translation loop for direct and main agent streams."""

from __future__ import annotations

import asyncio
import json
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
            tool_name = payload.get("name", "unknown")
            tool_id = payload.get("id", "")
            tool_args = payload.get("args", {})

            if is_main and tool_name in PLAN_TOOLS:
                continue

            _is_fast_emit = tool_name in FAST_EMIT_TOOLS
            if tool_id and tool_id in turn.displayed_tools:
                if _is_fast_emit and tool_args:
                    pass  # re-emit with updated args
                else:
                    continue
            if not tool_payloads._tool_args_ready(tool_name, tool_args):
                continue
            if tool_id:
                turn.displayed_tools.add(tool_id)

            is_skill_load = (
                tool_name == "view_text_file"
                and isinstance(tool_args, dict)
                and SKILL_MD_NAME in str(tool_args.get("file_path", ""))
            )
            if is_skill_load and tool_id:
                turn.skill_load_ids.add(tool_id)
                _sid = skills._extract_skill_id_from_path(str(tool_args.get("file_path", "")))
                if _sid:
                    turn.skill_id_by_tool_id[tool_id] = _sid
            if (
                tool_name in ("view_text_file", "Read")
                and not is_skill_load
                and tool_id
                and isinstance(tool_args, dict)
            ):
                turn.view_text_file_args[tool_id] = tool_args
            emit_name = "load_skill" if is_skill_load else tool_name
            display_name = "加载技能" if is_skill_load else display_names.tool_display_name(tool_name)
            safe_args = tool_args if isinstance(tool_args, dict) else {}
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
            yield {
                "type": "tool_call",
                "tool_name": emit_name,
                "tool_display_name": display_name,
                "tool_args": safe_args,
                "input": safe_args,
                "tool_id": tool_id,
                **({"subagent_name": subagent_name} if subagent_name else {}),
            }

        elif event_type == "tool_progress":
            yield {"type": "tool_progress", **payload}

        elif event_type == "tool_result":
            tool_name = payload.get("name", "unknown")
            tool_id = payload.get("id", "")
            if is_main and tool_name in PLAN_TOOLS:
                _pu = (payload.get("metadata") or {}).get("plan")
                if payload.get("status") == "success" and isinstance(_pu, dict) and _pu:
                    turn.last_plan = _pu
                    turn.plan_wrapped_up = tool_name == "wrap_up"
                    await run_db(
                        plan_progress.save_plan_progress,
                        str(turn.context.get("chat_id") or ""),
                        _pu,
                    )
                    yield {"type": "plan_update", **_pu}
                continue

            is_skill_result = (tool_id and tool_id in turn.skill_load_ids) or (
                tool_name == "view_text_file" and SKILL_MD_NAME in str(payload.get("content", ""))
            )
            if is_skill_result:
                if not is_main:
                    turn.direct_skill_count += 1
                tool_name = "load_skill"
            elif not is_main:
                turn.direct_tool_count += 1

            _missing_call = events._synthesize_missing_tool_call(
                tool_id, tool_name, turn.displayed_tools
            )
            if _missing_call is not None:
                turn.ontology_trace.append(
                    {
                        "type": "tool_call",
                        "tool_id": tool_id,
                        "tool_name": tool_name,
                        "input": {},
                    }
                )
                yield _missing_call

            tool_content = payload.get("content", "")
            try:
                tool_result_json = json.loads(tool_content) if tool_content else {}
            except json.JSONDecodeError:
                tool_result_json = {"result": tool_content}

            if is_skill_result:
                _sid = turn.skill_id_by_tool_id.get(
                    tool_id, ""
                ) or skills._extract_skill_id_from_path(str(tool_content))
                tool_result_json = await asyncio.to_thread(
                    tool_payloads._build_skill_load_payload, _sid
                )
            elif tool_name == "view_text_file":
                tool_result_json = tool_payloads._build_view_text_file_payload(
                    turn.view_text_file_args.get(tool_id, {}), tool_content
                )
            elif tool_name == "Read":
                tool_result_json = tool_payloads._build_read_tool_payload(
                    turn.view_text_file_args.get(tool_id, {}), tool_result_json
                )
            elif tool_name == "read_artifact":
                tool_result_json = tool_payloads._build_read_artifact_payload(tool_result_json)

            extracted_query = ""
            if isinstance(tool_result_json, dict) and "result" in tool_result_json:
                result_data = tool_result_json["result"]
                if isinstance(result_data, dict):
                    extracted_query = result_data.get("query", result_data.get("question", ""))

            cit_dicts = allocator.collect_citation_dicts(tool_id, turn.anchor_allocator)
            turn.all_citations.extend(cit_dicts)
            turn.ontology_trace.append(
                {
                    "type": "tool_result",
                    "tool_id": tool_id,
                    "tool_name": tool_name,
                    "result": ontology_evidence._bounded_trace_value(tool_result_json),
                    "citations": cit_dicts,
                }
            )

            tr_sa_name = ""
            if is_main and tool_name == "call_subagent":
                res_str = (
                    str(tool_result_json.get("result", ""))
                    if isinstance(tool_result_json, dict)
                    else str(tool_result_json)
                )
                if "【" in res_str and "】" in res_str:
                    tr_sa_name = res_str.split("【", 1)[1].split("】", 1)[0]

            yield {
                "type": "tool_result",
                "tool_name": tool_name,
                "tool_args": {"query": extracted_query} if extracted_query else {},
                "result": tool_result_json,
                "tool_id": tool_id,
                "citations": cit_dicts,
                "status": payload.get("status", "success"),
                "model_step": payload.get("model_step"),
                **({"subagent_name": tr_sa_name} if tr_sa_name else {}),
            }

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
