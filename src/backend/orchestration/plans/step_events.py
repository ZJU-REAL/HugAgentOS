"""Read a finished plan step's reply and tool activity out of its agent."""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from core.foundation.observability import log_writer

logger = logging.getLogger(__name__)


def _parse_tool_output(output: Any) -> Any:
    if isinstance(output, list):
        text_parts: List[str] = []
        for item in output:
            if isinstance(item, dict) and item.get("text") is not None:
                text_parts.append(str(item["text"]))
            elif isinstance(item, str):
                text_parts.append(item)
            elif getattr(item, "type", None) == "text":
                text_parts.append(getattr(item, "text", ""))
            else:
                return output
        if text_parts:
            joined = "\n".join(text_parts)
            try:
                return json.loads(joined)
            except (json.JSONDecodeError, ValueError):
                return joined
        return output
    if isinstance(output, str):
        try:
            return json.loads(output)
        except (json.JSONDecodeError, ValueError):
            return output
    return output


def extract_step_tool_events(
    mem_msgs: List[Any],
    *,
    step_id: str,
    user_id: str,
    chat_id: Optional[str],
    step_subagent_log_id: Any,
    step_tool_calls: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Extract tool_call / tool_result SSE events from agent memory and schedule tool logs."""
    events: List[Dict[str, Any]] = []
    pending_log: Dict[str, Dict[str, Any]] = {}
    try:
        for mem_msg in mem_msgs or []:
            has_blocks = getattr(mem_msg, "has_content_blocks", None)
            if not has_blocks:
                continue
            if has_blocks("tool_call"):
                for block in mem_msg.get_content_blocks("tool_call"):
                    tool_name = getattr(block, "name", "unknown")
                    tool_id = getattr(block, "id", "")
                    raw_input = getattr(block, "input", "") or ""
                    try:
                        tool_args = (
                            json.loads(raw_input) if isinstance(raw_input, str) else raw_input
                        )
                    except (json.JSONDecodeError, ValueError):
                        tool_args = {"_raw": raw_input}
                    step_tool_calls.append(
                        {"tool_name": tool_name, "tool_id": tool_id, "tool_args": tool_args}
                    )
                    pending_log[tool_id] = {"tool_name": tool_name, "tool_args": tool_args}
                    events.append(
                        {
                            "type": "tool_call",
                            "step_id": step_id,
                            "tool_name": tool_name,
                            "tool_id": tool_id,
                            "tool_args": tool_args,
                        }
                    )
            if has_blocks("tool_result"):
                for block in mem_msg.get_content_blocks("tool_result"):
                    tool_name = getattr(block, "name", "unknown")
                    tool_id = getattr(block, "id", "")
                    content = _parse_tool_output(getattr(block, "output", []) or [])
                    try:
                        call = pending_log.pop(tool_id, {})
                        log_writer.schedule_tool_call_write(
                            {
                                "user_id": user_id or None,
                                "chat_id": chat_id or None,
                                "tool_name": call.get("tool_name") or tool_name,
                                "tool_call_id": tool_id,
                                "tool_args": call.get("tool_args"),
                                "tool_result": content,
                                "status": "success",
                                "source": "subagent",
                                "subagent_log_id": step_subagent_log_id,
                            }
                        )
                    except Exception:
                        logger.debug("plan tool log failed", exc_info=True)
                    for entry in step_tool_calls:
                        if entry.get("tool_id") == tool_id and "result" not in entry:
                            entry["result"] = content
                            entry["status"] = "success"
                            break
                    events.append(
                        {
                            "type": "tool_result",
                            "step_id": step_id,
                            "tool_name": tool_name,
                            "tool_id": tool_id,
                            "result": content,
                        }
                    )
    except Exception as exc:
        logger.warning("[plan-exec] Failed to extract tool calls from memory: %s", exc)
    for tid, rec in list(pending_log.items()):
        log_writer.schedule_tool_call_write(
            {
                "user_id": user_id or None,
                "chat_id": chat_id or None,
                "tool_name": rec.get("tool_name", "unknown"),
                "tool_call_id": tid,
                "tool_args": rec.get("tool_args"),
                "status": "failed",
                "error_message": "no tool_result received",
                "source": "subagent",
                "subagent_log_id": step_subagent_log_id,
            }
        )
    return events


def extract_reply_text(reply: Any) -> str:
    if not hasattr(reply, "content"):
        return str(reply).strip()
    if isinstance(reply.content, str):
        return reply.content.strip()
    if isinstance(reply.content, list):
        parts = [
            (
                block.text
                if hasattr(block, "text")
                else (block["text"] if isinstance(block, dict) and "text" in block else block)
            )
            for block in reply.content
            if hasattr(block, "text")
            or (isinstance(block, dict) and "text" in block)
            or isinstance(block, str)
        ]
        return "\n".join(parts).strip()
    return str(reply.content).strip()
