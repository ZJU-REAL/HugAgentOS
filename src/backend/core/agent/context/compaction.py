"""The rules of compaction, without I/O: where history is split and what a summary row looks like."""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Tuple

from core.agent.constants import SESSION_CONTEXT_META_KEY
from core.agent.context.content import image_token_reserve
from core.agent.context.items import make_text_context_item
from core.agent.context.model_steps import explode_history_rows
from core.foundation.harness.constants import KIND_COMPACTION


class CompactionPhase(str, Enum):
    MID_TURN = "mid_turn"
    PRE_TURN = "pre_turn"
    POST_TURN = "post_turn"


APPROX_BYTES_PER_TOKEN = 4

SUMMARIZATION_PROMPT = (
    "You are performing a CONTEXT CHECKPOINT COMPACTION. Create a handoff summary "
    "for another LLM that will resume the task.\n\n"
    "Include:\n"
    "- Current progress and key decisions made\n"
    "- Important context, constraints, or user preferences\n"
    "- What remains to be done (clear next steps)\n"
    "- Any critical data, examples, or references needed to continue\n\n"
    "Be concise, structured, and focused on helping the next LLM seamlessly continue the work.\n"
    "Write the summary in the same language as the conversation.\n"
)

SUMMARY_PREFIX = (
    "Another language model started to solve this problem and produced a summary of "
    "its thinking process. You also have access to the state of the tools that were "
    "used by that language model. Use this to build on the work that has already been "
    "done and avoid duplicating work. Here is the summary produced by the other "
    "language model, use the information in this summary to assist with your own analysis:"
)


def approx_token_count(text: str) -> int:
    return (len(text.encode("utf-8")) + APPROX_BYTES_PER_TOKEN - 1) // APPROX_BYTES_PER_TOKEN


def _message_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        pieces: List[str] = []
        for item in content:
            if isinstance(item, str) and item:
                pieces.append(item)
            elif isinstance(item, dict) and item.get("type") in (
                None,
                "text",
                "input_text",
                "output_text",
            ):
                if t := (item.get("text") or item.get("output") or ""):
                    pieces.append(str(t))
        return "\n".join(pieces)
    return str(content)


def _tool_output_text(output: Any) -> str:
    if isinstance(output, str):
        return output
    if isinstance(output, list):
        parts: List[str] = []
        for item in output:
            if hasattr(item, "model_dump"):
                item = item.model_dump(mode="json")
            if image_token_reserve(item):
                parts.append(f"[image: {item.get('name') or 'image attachment'}]")
            elif isinstance(item, dict):
                parts.append(str(item["text"]) if item.get("text") is not None else str(item))
            elif isinstance(item, str):
                parts.append(item)
            else:
                text = getattr(item, "text", None)
                parts.append(str(text) if text is not None else str(item))
        return "\n".join(parts)
    return str(output) if output is not None else ""


def render_content_for_summary(content: Any) -> str:
    """Render one message's content into full text for summarization and token estimation."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return str(content)
    pieces: List[str] = []
    for item in content:
        if isinstance(item, str):
            if item:
                pieces.append(item)
            continue
        if not isinstance(item, dict):
            continue
        btype = item.get("type")
        if btype in (None, "text", "input_text", "output_text"):
            if t := (item.get("text") or item.get("output") or ""):
                pieces.append(str(t))
        elif image_token_reserve(item) and btype == "data":
            pieces.append(f"[image: {item.get('name') or 'image attachment'}]")
        elif btype == "thinking":
            if t := (item.get("thinking") or ""):
                pieces.append(f"[thinking]\n{t}")
        elif btype in ("tool_call", "tool_use"):
            pieces.append(
                f"[tool_call {item.get('name') or 'unknown_tool'}] arguments: {item.get('input') or ''}"
            )
        elif btype == "tool_result":
            out = item.get("output")
            pieces.append(
                f"[tool_result {item.get('name') or 'unknown_tool'}]\n{_tool_output_text(item.get('content', '') if out is None else out)}"
            )
    return "\n".join(pieces)


def is_compact_command(text: str) -> bool:
    """A user's ``/compact`` message: a command, never part of the conversation."""
    return text.strip() == "/compact"


def is_summary_message(text: str) -> bool:
    return text.startswith(SUMMARY_PREFIX + "\n")


def is_summary_row(row: Dict[str, Any]) -> bool:
    meta = row.get(SESSION_CONTEXT_META_KEY)
    if isinstance(meta, dict) and meta.get("kind") == KIND_COMPACTION:
        return True
    return row.get("role") == "user" and is_summary_message(_message_text(row.get("content")))


def estimate_content_tokens(content: Any) -> int:
    return approx_token_count(render_content_for_summary(content)) + image_token_reserve(content)


def _tool_call_ids(row: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    calls, results = [], []
    if isinstance(content := row.get("content"), list):
        for b in content:
            if isinstance(b, dict):
                if b.get("type") in ("tool_call", "tool_use"):
                    calls.append(str(b.get("id") or ""))
                elif b.get("type") == "tool_result":
                    results.append(str(b.get("id") or ""))
    return calls, results


def split_history_for_compaction(
    history: List[Dict[str, Any]],
    *,
    keep_recent_tokens: int,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Return ``(older, recent)`` split on a legal balanced ReAct step boundary."""
    rows = explode_history_rows(history)
    if not rows:
        return [], []
    budget = max(0, int(keep_recent_tokens))
    balanced_before: List[bool] = []
    pending: set[str] = set()
    for row in rows:
        balanced_before.append(not pending)
        calls, results = _tool_call_ids(row)
        pending.update(calls)
        pending.difference_update(results)
    balanced_before.append(not pending)

    tokens_from: List[int] = [0] * (len(rows) + 1)
    for idx in range(len(rows) - 1, -1, -1):
        tokens_from[idx] = tokens_from[idx + 1] + estimate_content_tokens(rows[idx].get("content"))

    cut = len(rows)
    for idx, row in enumerate(rows):
        role = str(row.get("role") or "user")
        if (
            role == "tool"
            or (role in ("user", "human") and is_summary_row(row))
            or not balanced_before[idx]
        ):
            continue
        if tokens_from[idx] <= budget:
            cut = idx
            break
    return rows[:cut], rows[cut:]


def format_summary_text(summary_suffix: str) -> str:
    return f"{SUMMARY_PREFIX}\n{summary_suffix}"


def build_compacted_history(
    summary_text: str, recent: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    summary = summary_text or "(no summary available)"
    summary_item = make_text_context_item(
        summary,
        item_id="compaction:summary",
        kind=KIND_COMPACTION,
        origin="harness:compaction",
        trust="system",
        created_seq=0,
        priority=850,
        token_budget=20_000,
        cache_class="checkpoint",
    )
    return [
        {"role": "user", "content": summary, SESSION_CONTEXT_META_KEY: summary_item.to_manifest()},
        *(dict(row) for row in recent),
    ]
