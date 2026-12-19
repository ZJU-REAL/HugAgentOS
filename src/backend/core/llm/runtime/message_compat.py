"""Message format conversion between dict messages and AgentScope Msg objects."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Dict, List
from agentscope.message import Msg

from core.llm.constants import (
    CONTEXT_META_KEY,
    CONTEXT_SEQUENCE_STRIDE,
    SESSION_CONTEXT_META_KEY,
    VISIBILITY_MODEL,
)
from core.llm.context import message_defaults


def _provenance(
    explicit: Mapping[str, Any], role: str, block_type: str, *, created_seq: int, index: int
) -> Dict[str, Any]:
    """Where one history block came from, as the context adapter reads it back.

    Only identity, position and policy travel here; the content hash and token
    estimate are left to the per-request assembly, which derives them from the
    block itself.
    """
    return {
        "item_id": str(explicit.get("item_id") or f"session:{created_seq}:block:{index}"),
        **message_defaults.resolve_provenance(
            explicit,
            message_defaults.defaults(role, block_type),
            block_type,
            default_seq=created_seq * CONTEXT_SEQUENCE_STRIDE + index,
        ),
        "pair_id": explicit.get("pair_id") or None,
        "message_group": f"session:{created_seq}",
    }


def dict_to_msg(d: Mapping[str, Any], *, created_seq: int = 0) -> Msg:
    """Render one persisted history row as the AgentScope message the model sees.

    ``content`` may be a ``str`` or a ``list[ContentBlock]``. Each block carries
    its provenance entry in ``metadata`` so budgeting and compaction later know
    what it is and where it sits; the message is built once, straight from the
    row.
    """
    raw_role = d.get("role", "user")
    role = message_defaults.message_role(raw_role)
    name = str(d.get("name", raw_role) or role)
    content = d.get("content", "")
    blocks = (
        content
        if isinstance(content, list)
        else ([{"type": "text", "text": content}] if content else [])
    )
    explicit = d.get(SESSION_CONTEXT_META_KEY)
    if not isinstance(explicit, Mapping):
        explicit = {}

    kept: List[Any] = []
    entries: List[Dict[str, Any]] = []
    render_role = ""
    for index, block in enumerate(blocks):
        block_type = str(
            (block.get("type") if isinstance(block, Mapping) else getattr(block, "type", ""))
            or ""
        )
        entry = _provenance(explicit, role, block_type, created_seq=created_seq, index=index)
        if entry["visibility"] != VISIBILITY_MODEL:
            continue
        # One row renders as one message, in the role of its first visible
        # block; a row never mixes render roles.
        if entries and entry["render_role"] != render_role:
            break
        render_role = entry["render_role"]
        kept.append(block)
        entries.append(entry)
    return Msg(
        name=name,
        role=render_role or role,
        content=kept,
        metadata={CONTEXT_META_KEY: entries},
    )


def session_to_msgs(session_messages: List[Dict[str, Any]]) -> List[Any]:
    """Convert dict session messages into list[Msg] for writing into agent.state.context.

    AgentScope 2.0 removed the memory module; callers use
    ``agent.state.context.extend(session_to_msgs(history))`` instead of 1.x's
    ``await load_session_into_memory(history, agent.memory)``.

    This is also where tool-returned media stops being a reference and becomes
    bytes again (:func:`core.llm.runtime.tool_media_store.hydrate_rows`). Everything
    upstream — replay, the compaction checkpoint, the run's recovery snapshot —
    carries the sha256 only, because none of them needs the pixels and all of
    them get JSON-serialized; this is the first point where something does.
    """
    from core.llm.runtime.tool_media_store import hydrate_rows

    return [
        dict_to_msg(message, created_seq=index)
        for index, message in enumerate(hydrate_rows(session_messages))
        if message.get("content")
    ]


def flatten_tool_output(output: Any) -> str:
    """Flatten a ToolResultBlock.output into plain text.

    In AgentScope 2.0, ``output`` may be a ``str`` or ``list[TextBlock|dict|str]``
    (TextBlock is a pydantic object; dict is the history-replay form). Extract
    the text uniformly and join. Reused by middlewares / summarization and
    other call sites, so each doesn't hand-roll the same traversal.
    """
    if isinstance(output, str):
        return output
    if isinstance(output, (list, tuple)):
        parts: list[str] = []
        for item in output:
            if isinstance(item, Mapping):
                text_val = item.get("text")
                parts.append(str(text_val) if text_val is not None else str(item))
            elif getattr(item, "type", None) == "text":
                parts.append(getattr(item, "text", ""))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    return str(output) if output is not None else ""


def _format_tool_output(output: Any) -> str:
    """Format tool output for inclusion in shared context messages."""
    if isinstance(output, str):
        return output[:2000] if len(output) > 2000 else output
    # In 2.0, output is often list[TextBlock|dict] (pydantic blocks); json.dumps
    # would fail and degrade to repr. Extract text via flatten_tool_output
    # first, then truncate.
    if isinstance(output, (list, tuple)):
        text = flatten_tool_output(output)
        return text[:2000] if len(text) > 2000 else text
    try:
        text = json.dumps(output, ensure_ascii=False)
        return text[:2000] if len(text) > 2000 else text
    except (TypeError, ValueError):
        return str(output)[:2000]


def extract_messages_from_context(context: List[Msg]) -> list[dict]:
    """Extract messages from agent.state.context (list[Msg]) into a list of dicts, preserving tool-call blocks.

    Used in shared-context scenarios: passing the main agent's context to a
    sub-agent. AgentScope 2.0: content blocks are pydantic models (attribute
    access b.name / b.input / b.output); the tool-call block type was renamed
    from 1.x's "tool_use" to "tool_call", and b.input is already a JSON string.
    """
    messages: list[dict] = []
    for msg in context:
        d: dict[str, str] = {"role": msg.role, "content": msg.get_text_content() or ""}

        tool_call_blocks = (
            msg.get_content_blocks("tool_call") if msg.has_content_blocks("tool_call") else []
        )
        tool_result_blocks = (
            msg.get_content_blocks("tool_result") if msg.has_content_blocks("tool_result") else []
        )

        if tool_call_blocks:
            tool_desc = "\n".join(
                f"[调用工具 {getattr(b, 'name', '')}] 参数: {getattr(b, 'input', '') or ''}"
                for b in tool_call_blocks
            )
            d["content"] += f"\n\n{tool_desc}"

        if tool_result_blocks:
            result_desc = "\n".join(
                f"[工具结果 {getattr(b, 'name', '')}]\n{_format_tool_output(getattr(b, 'output', ''))}"
                for b in tool_result_blocks
            )
            d["content"] += f"\n\n{result_desc}"

        messages.append(d)
    return messages


def extract_text_from_chat_response(response: Any) -> str:
    """Extract text content from a ChatResponse or Msg object."""
    # ChatResponse
    content = getattr(response, "content", None)
    if content is None:
        return ""

    if isinstance(content, str):
        return content

    if isinstance(content, list):
        text_parts = []
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    text_parts.append(block.get("text", ""))
            elif isinstance(block, str):
                text_parts.append(block)
            # 2.0: content blocks are pydantic objects (attribute access)
            elif getattr(block, "type", None) == "text":
                text_parts.append(getattr(block, "text", ""))
        return "".join(text_parts)

    return str(content)
