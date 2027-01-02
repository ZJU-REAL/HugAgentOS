"""Convert persisted chat rows into model-facing compaction history."""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

from core.chat.constants import PROJECT_MOVE_KEY
from core.chat.messages import inflight, project_move
from core.chat.messages.rendering import build_effective_user_message
from core.agent.context.model_steps import (
    assistant_row_replay,
    record_assistant_step,
    split_before_input,
)
from core.chat.messages.rendering import render_reference_block
from core.agent.constants import SESSION_CONTEXT_META_KEY
from core.foundation.harness.constants import KIND_COMPACTION
from core.agent.context.compaction import is_compact_command


def _cancelled_steps(steps: Any, content: str) -> Any:
    """Keep the displayed unfinished answer after the last completed step.

    Completed steps are authoritative for native reasoning and tool pairing.
    The display projection can additionally contain a text tail from the model
    call the user cancelled. Never promote that call's incomplete reasoning.
    """
    if not isinstance(steps, list) or not steps or not content:
        return steps
    step_texts = [
        "".join(
            str(block.get("text") or "")
            for block in step.get("blocks") or []
            if isinstance(block, Mapping) and block.get("type") == "text"
        )
        for step in steps
        if step.get("kind") == "assistant"
    ]
    completed_text = "".join(step_texts)
    final_text = next((text for text in reversed(step_texts) if text), "")
    if content.startswith(completed_text):
        tail = content[len(completed_text) :]
    elif final_text and content.startswith(final_text):
        # content_replace resets the display but retains earlier model steps.
        tail = content[len(final_text) :]
    else:
        # A divergent older display record cannot be spliced into native steps.
        # Keep it explicitly labelled rather than guessing a continuation.
        tail = "\n[中断前已显示的回答，与完整步骤记录不一致]\n" + content
    if not tail:
        return steps
    return [
        *steps,
        record_assistant_step([{"type": "text", "text": tail}], provider="", model="", protocol=""),
    ]


def covered_answer_part(message_id: str, history: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Which part of a still running answer a mid-turn summary of ``history`` contains.

    Mid-turn compaction runs between two model calls, so the part ends with the last tool
    result in the context; an answer without one has contributed no step yet.
    """
    results = [
        str(block.get("id") or "")
        for row in history
        if isinstance(row.get("content"), list)
        for block in row["content"]
        if isinstance(block, Mapping) and block.get("type") == "tool_result"
    ]
    return {"message_id": message_id, "through_tool_call_id": results[-1] if results else ""}


def checkpoint_covered_answer(checkpoint: Any) -> Optional[Dict[str, Any]]:
    """What :func:`covered_answer_part` recorded on ``checkpoint``, if anything."""
    manifest = (getattr(checkpoint, "extra_data", None) or {}).get("replacement_manifest") or {}
    part = manifest.get("covered_answer")
    return part if isinstance(part, dict) else None


def _steps_after(steps: List[Any], through_tool_call_id: str) -> List[Any]:
    """The steps a checkpoint did not see yet: everything after the given call's result.

    Blocks injected ahead of the question were in the summarised context as well. A provider
    may reuse call ids, so the first match counts: repeating a step is harmless, losing one is not.
    """
    results = [
        [str(block.get("id") or "") for block in step.get("blocks") or [] if block.get("type") == "tool_result"]
        for step in steps
    ]
    start = 0
    while start < len(steps) and steps[start].get("before_input"):
        start += 1
    if through_tool_call_id:
        start = next((i + 1 for i, ids in enumerate(results) if through_tool_call_id in ids), start)
    while start < len(steps) and results[start]:  # Results of the same model call.
        start += 1
    return steps[start:]


def normalize_rows(
    rows: List[Any],
    live_run_ids: frozenset = frozenset(),
    *,
    covered_answer: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Normalize message rows, excluding internal compaction checkpoints.

    ``covered_answer`` (:func:`checkpoint_covered_answer`) names the answer whose first steps
    the preceding summary already holds; only its later steps are replayed.

    A row still being written by a live run is skipped: it is half-written by
    definition and would show the model a truncated version of its own reply.
    A ``/compact`` turn (the command and its reply) is skipped too: it is an
    instruction to the system, not conversation, so it neither reaches the
    model nor counts as new history for the next compaction.
    """
    out: List[Dict[str, Any]] = []
    # Where the latest user row starts: blocks the run injected ahead of the
    # user's message (attachment previews) go back in front of it.
    turn_start = 0
    in_command_turn = False
    for msg in rows:
        role = getattr(msg, "role", None)
        extra = getattr(msg, "extra_data", None) or {}
        if role == "system" and extra.get("kind") == KIND_COMPACTION:
            continue
        owner = inflight.marker(extra)
        if owner and owner["run_id"] in live_run_ids:
            continue
        content = getattr(msg, "content", "")
        if role == "user":
            in_command_turn = isinstance(content, str) and is_compact_command(content)
        if in_command_turn and role in ("user", "assistant"):
            continue
        if role == "assistant" and extra.get("model_history_display_only"):
            continue
        if role == "user":
            quoted = extra.get("quoted_follow_up")
            row = {
                "role": "user",
                "content": project_move.with_notice(
                    build_effective_user_message(
                        content,
                        quoted,
                        render_reference_block(extra.get("referenced_chats")),
                    ),
                    extra.get(PROJECT_MOVE_KEY),
                ),
            }
            if isinstance(extra.get(SESSION_CONTEXT_META_KEY), dict):
                row[SESSION_CONTEXT_META_KEY] = dict(extra[SESSION_CONTEXT_META_KEY])
            turn_start = len(out)
            out.append(row)
        elif role == "assistant":
            steps = getattr(msg, "model_steps", None)
            if extra.get("cancelled"):
                steps = _cancelled_steps(steps, content or "")
            if covered_answer and steps and covered_answer.get("message_id") == getattr(msg, "message_id", None):
                steps = _steps_after(steps, str(covered_answer.get("through_tool_call_id") or ""))
                content = ""  # Every step was covered: the text must not stand in for them.
            before, after = split_before_input(
                assistant_row_replay(
                    content=content or "",
                    model_steps=steps,
                    cancelled=bool(extra.get("cancelled")),
                )
            )
            out[turn_start:turn_start] = before
            out.extend(after)
        else:
            row = {"role": role or "user", "content": content}
            if isinstance(extra.get(SESSION_CONTEXT_META_KEY), dict):
                row[SESSION_CONTEXT_META_KEY] = dict(extra[SESSION_CONTEXT_META_KEY])
            out.append(row)
    return out
