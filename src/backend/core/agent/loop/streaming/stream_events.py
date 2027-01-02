"""Map AgentScope reply events to SSE events.

The functions take the :class:`~core.agent.loop.streaming.streaming_agent.StreamingAgent` whose reply they
translate as ``stream``: what one event leaves for the next (open tool calls, buffered
arguments, usage) lives on it.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from core.agent import constants as llm_constants
from core.agent.constants import INTERRUPTED_BY_META_KEY, INTERRUPTED_BY_STEER
from core.agent.context.budget.usage import build_context_usage_snapshot
from core.agent.loop.streaming.tool_warnings import note_tool_call
from core.foundation.infra.failures import record_best_effort_failure
from core.foundation.observability import log_writer

if TYPE_CHECKING:
    from core.agent.loop.streaming.streaming_agent import StreamingAgent

logger = logging.getLogger(__name__)

Event = Tuple[str, Any]

_DELTA_EVENTS = frozenset({"TextBlockDeltaEvent", "ThinkingBlockDeltaEvent", "ToolCallDeltaEvent"})


def is_delta_event(ev: Any) -> bool:
    """A streaming delta: mapped synchronously, one per raw token."""
    return type(ev).__name__ in _DELTA_EVENTS


def map_delta(stream: StreamingAgent, ev: Any) -> Optional[Event]:
    """Map one delta event (see :func:`is_delta_event`); None when it shows nothing."""
    nm = type(ev).__name__
    delta = getattr(ev, "delta", "") or ""
    if not delta:
        return None
    if nm == "TextBlockDeltaEvent":
        # Answer text goes out as-is; reasoning only ever arrives on the
        # separate thinking channel below.
        return ("text_delta", delta)
    if nm == "ThinkingBlockDeltaEvent":
        # Thinking off: the model may still reason; the user asked not to see it.
        return ("thinking_delta", delta) if stream.show_thinking else None
    tid = _call_id(ev)
    stream._tool_args_buf.setdefault(tid, []).append(delta)
    return (
        "tool_call_delta",
        {"name": stream._tool_name_buf.get(tid, "unknown"), "id": tid, "delta": delta},
    )


async def map_event(
    stream: StreamingAgent, ev: Any, *, result_step: Optional[Dict[str, Any]] = None
) -> List[Event]:
    """Map a single non-delta reply_stream event into 0..N SSE events (deltas: :func:`map_delta`).

    Event types not listed are never forwarded, internal only: lifecycle (ReplyStart/End,
    the various *Start/*End) + DataBlockStart/Delta (model-produced image_chunk — currently
    no downstream consumer and the configured models only take images as input, so
    intentionally dropped; add a branch when support is needed).
    """
    name = type(ev).__name__
    if name == "ToolResultEndEvent":
        return await _tool_result_ended(stream, ev, result_step)
    mapper = _MAPPERS.get(name)
    return mapper(stream, ev) if mapper is not None else []


def tool_log_row(
    stream: StreamingAgent, call_id: str, call: Optional[Dict[str, Any]], *, failure: Optional[str]
) -> Dict[str, Any]:
    """What a finished or abandoned tool call always records; ``failure`` None means it succeeded.

    user_id/chat_id are carried explicitly: the writer runs outside this
    context, so it can never rely on contextvars.
    """
    call = call or {}
    started = call.get("started_monotonic")
    return {
        "user_id": stream.agent.state.user_id or None,
        "chat_id": stream.agent.state.chat_id or None,
        "tool_name": call.get("tool_name") or "unknown",
        "tool_call_id": call_id,
        "tool_args": call.get("tool_args"),
        "status": "success" if failure is None else "failed",
        "error_message": failure,
        "duration_ms": int((time.monotonic() - started) * 1000) if started else None,
        "started_at": call.get("started_at"),
    }


def _call_id(ev: Any) -> str:
    return getattr(ev, "tool_call_id", "") or ""


def _tool_call_started(stream: StreamingAgent, ev: Any) -> List[Event]:
    tid = _call_id(ev)
    name = getattr(ev, "tool_call_name", "") or "unknown"
    stream._tool_name_buf[tid] = name
    stream._tool_args_buf[tid] = []
    stream._pending_tool_calls[tid] = {
        "tool_name": name,
        "tool_args": None,
        "started_monotonic": time.monotonic(),
        "started_at": datetime.now(timezone.utc),
    }
    return [("tool_call_start", {"name": name, "id": tid})]


def _tool_call_ended(stream: StreamingAgent, ev: Any) -> List[Event]:
    tid = _call_id(ev)
    name = stream._tool_name_buf.pop(tid, "unknown")
    raw = "".join(stream._tool_args_buf.pop(tid, ()))
    try:
        args = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        args = {"_raw": raw}
    if (call := stream._pending_tool_calls.get(tid)) is not None:
        call["tool_args"] = args
    note_tool_call(stream._tools_seen, name, args)
    return [("tool_call", {"name": name, "args": args, "id": tid})]


def _tool_result_text(stream: StreamingAgent, ev: Any) -> List[Event]:
    if delta := getattr(ev, "delta", "") or "":
        stream._tool_result_buf.setdefault(_call_id(ev), []).append(delta)
    return []


async def _tool_result_ended(
    stream: StreamingAgent, ev: Any, result_step: Optional[Dict[str, Any]]
) -> List[Event]:
    tid = _call_id(ev)
    content = "".join(stream._tool_result_buf.pop(tid, ()))
    if result_step is None:
        result_step = await stream.tool_result_step(tid)
    raw_state = getattr(ev, "state", "") or ""
    state = str(getattr(raw_state, "value", raw_state) or "")
    if (getattr(ev, "metadata", None) or {}).get(INTERRUPTED_BY_META_KEY) == INTERRUPTED_BY_STEER:
        # ManifestBoundAgent hands the agent an error so that the run goes on.
        state = "interrupted"
    call = stream._pending_tool_calls.pop(tid, None)
    called = (call or {}).get("tool_name")
    name = (
        getattr(ev, "tool_call_name", "") or called or stream._tool_name_buf.get(tid) or "unknown"
    )
    link = dict((getattr(stream.agent.state, "tool_effect_links", None) or {}).pop(tid, {}))
    try:
        failed = state in {"error", "denied", "interrupted"} or looks_like_tool_error(content)
        log_writer.schedule_tool_call_write(
            {
                **tool_log_row(stream, tid, call, failure=content if failed else None),
                "tool_name": called or name,
                "tool_result": content,
                "run_id": stream.agent.state.run_id or None,
                "effect_id": link.get("effect_id"),
                "result_id": link.get("result_id"),
            }
        )
    except Exception:  # noqa: BLE001
        logger.debug("tool_call log persist failed", exc_info=True)
    return [
        # Persist the canonical result before any UI filtering (notably
        # update_plan). The consumer must finish this event before the
        # display-only result can announce completion.
        ("model_step", result_step),
        (
            "tool_result",
            {"name": name, "id": tid, "content": content, "status": state, "metadata": link},
        ),
    ]


def _model_call_started(stream: StreamingAgent, ev: Any) -> List[Event]:
    # Marks the wire as "waiting on the model": silence then is model progress.
    stream._model_call_inflight = True
    # Agent construction and manifest-backed tool assembly happen before
    # this event. Surface the provider-dispatch boundary accurately.
    return [("model_call_start", None)]


def _model_call_ended(stream: StreamingAgent, ev: Any) -> List[Event]:
    stream._model_call_inflight = False
    # The hook adapter recorded this response before the event was
    # queued; hand the record downstream in the same order.
    steps: List[Event] = [("model_step", step) for step in stream._drain_model_steps()]
    usage = {
        "prompt_tokens": int(getattr(ev, "input_tokens", 0) or 0),
        "completion_tokens": int(getattr(ev, "output_tokens", 0) or 0),
    }
    stream._usage_records.append(usage)
    # Compaction usage is anchored by CompactingAgent._save_to_context
    # after the response is saved. AgentScope emits this event first;
    # observing here would count that response again as new content.
    stream._context_usage = build_context_usage_snapshot(
        stream.agent, **usage, model_call_index=len(stream._usage_records)
    )
    return [*steps, ("context_usage", dict(stream._context_usage))]


def _user_confirm_required(stream: StreamingAgent, ev: Any) -> List[Event]:
    # 2.0 native HITL (distinct from the myspace gate); our tools default to ALLOW, so this rarely triggers.
    try:
        calls = [
            {key: getattr(call, key, "") for key in ("id", "name", "input")}
            for call in (getattr(ev, "tool_calls", []) or [])
        ]
    except Exception as error:  # noqa: BLE001
        record_best_effort_failure("core.agent.loop.streaming.stream_events:map_event", error)
        return []
    return [("file_confirm", {"reply_id": getattr(ev, "reply_id", ""), "tool_calls": calls})]


def _max_iters_exceeded(stream: StreamingAgent, ev: Any) -> List[Event]:
    return [("error", {"kind": "exceed_max_iters", "name": getattr(ev, "name", "")})]


_MAPPERS = {
    "ToolCallStartEvent": _tool_call_started,
    "ToolCallEndEvent": _tool_call_ended,
    "ToolResultTextDeltaEvent": _tool_result_text,
    "ModelCallStartEvent": _model_call_started,
    "ModelCallEndEvent": _model_call_ended,
    "RequireUserConfirmEvent": _user_confirm_required,
    "ExceedMaxItersEvent": _max_iters_exceeded,
}


def looks_like_tool_error(content: str) -> bool:
    """Whether a tool that reported success returned an error text."""
    s = (content or "").strip()
    if not s:
        return False
    head = s[:64]
    if s.startswith(
        (
            '{"error"',
            "{'error'",
            "Error executing tool",
            "Error: ",
            "Traceback (most recent call last)",
        )
    ):
        return True
    if '"ok": false' in head or '"ok":false' in head or "validation error for" in head:
        return True
    if "不存在或已删除" in s or "无权访问" in head:
        return True
    # Every match opens with the literal prefix: find it at memchr speed and let
    # the regex start there, so a large result without one is not regex-scanned.
    start = s.find(llm_constants.HTTP_ERR_PREFIX)
    return start >= 0 and llm_constants.HTTP_ERR_RE.search(s, start) is not None
