"""What a running turn adds to its context, rendered as messages with a position of their own."""
from __future__ import annotations
from core.agent.context.messages.adapter import AgentScopeContextAdapter
from dataclasses import replace
from typing import Any, Mapping, Sequence
from agentscope.message import Msg, TextBlock
from core.agent.context.items import ContextItem, make_text_context_item
from core.agent.constants import CONTEXT_SEQUENCE_STRIDE

def append_state_context_item(state: Any, item: ContextItem) -> Msg:
    """Render and append one explicitly-provenanced item to AgentScope state."""
    message = render_context_item(item)
    state.context.append(message)
    return message


def render_text_block(text: str) -> TextBlock:
    """Construct an AgentScope text block inside the SDK adapter boundary."""
    return TextBlock(type="text", text=str(text or ""))


def next_context_sequence(messages: Sequence[Any]) -> int:
    """Allocate one monotonic sequence across replay and live injections."""
    max_sequence = -CONTEXT_SEQUENCE_STRIDE
    for message_index, message in enumerate(messages):
        entries = AgentScopeContextAdapter.metadata_entries(message)
        blocks = list(getattr(message, "content", None) or [])
        for block_index, _block in enumerate(blocks or [None]):
            explicit = entries[block_index] if block_index < len(entries) else {}
            candidate = explicit.get("created_seq")
            if candidate is None:
                candidate = message_index * CONTEXT_SEQUENCE_STRIDE + block_index
            try:
                max_sequence = max(max_sequence, int(candidate))
            except (TypeError, ValueError):
                continue
    return ((max_sequence // CONTEXT_SEQUENCE_STRIDE) + 1) * CONTEXT_SEQUENCE_STRIDE


def next_request_sequence(messages: Sequence[Any]) -> int:
    """Reserve a pre-reply lane above the context tail for the user instruction.

    AgentScope runs ``on_reply`` middleware before it appends ``inputs`` to
    state. File/project attachment middleware can therefore add a few explicit
    context items first without colliding with the request's sequence. The
    sequence no longer decides message order — the assembler emits items in
    context order — it only keeps identifiers distinct and marks recency for
    budget eviction.
    """
    pre_reply_slots = 64
    return next_context_sequence(messages) + pre_reply_slots * CONTEXT_SEQUENCE_STRIDE


def render_context_item(item: ContextItem) -> Msg:
    """Render one IR item for ``Agent.reply`` without mutating agent state."""
    messages = AgentScopeContextAdapter().messages_from_items([item])
    if len(messages) != 1:
        raise ValueError("context item did not render to exactly one message")
    return messages[0]


def render_session_input(message: Mapping[str, Any], *, created_seq: int) -> Msg:
    """Render one pending positional row at an explicit live request sequence."""
    context_adapter = AgentScopeContextAdapter()
    items = context_adapter.items_from_session_dict(message, created_seq=0)
    # A live input occupies a new request lane, even when replay metadata
    # contains an old identity. Rebasing only its sequence leaves session:0
    # IDs behind and collides with the first history row on background wakes.
    positioned = [
        replace(
            item,
            item_id=f"request:{created_seq}:block:{index}",
            created_seq=created_seq + index,
            message_group=f"request:{created_seq}",
            unit_id=f"request:{created_seq}:{item.unit_id}",
        )
        for index, item in enumerate(items)
    ]
    rendered = context_adapter.messages_from_items(positioned)
    if len(rendered) != 1:
        raise ValueError("session input did not render to exactly one message")
    return rendered[0]


def append_context_text(agent: Any, text: str, *, origin: str, **item_fields: Any) -> Msg:
    """Append provenanced text without creating AgentScope messages elsewhere.

    ``item_fields`` are the other fields of :func:`make_text_context_item`; the
    item's identity and position are allocated here.
    """
    created_seq = next_context_sequence(agent.state.context)
    item = make_text_context_item(
        text,
        item_id=f"{origin}:{created_seq}",
        origin=origin,
        created_seq=created_seq,
        **item_fields,
    )
    return append_state_context_item(agent.state, item)
