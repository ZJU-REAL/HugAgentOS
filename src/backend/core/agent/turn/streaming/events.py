"""Helpers for the agent event stream: synthesized tool calls and scoped log context."""

from __future__ import annotations

from typing import Any, AsyncIterator, Dict, Optional

import core.foundation.config.display_names as display_names
from core.foundation.observability import log_context


def synthesize_missing_tool_call(
    tool_id: str, tool_name: str, displayed_tools: set
) -> Optional[Dict[str, Any]]:
    """Build the ``tool_call`` event a tool never got, or ``None`` if it already has one.

    ``tool_args_ready`` holds back a card while streamed args are incomplete, but a
    zero-argument tool keeps empty args forever. Without a card the frontend binds the
    result onto whichever parallel sibling is still running, so the missing call is
    emitted right before its result.

    The caller must pass the already-resolved (post skill-load override) tool
    name, and must have skipped tools that intentionally render no card.
    """
    if not tool_id or tool_id in displayed_tools:
        return None
    displayed_tools.add(tool_id)
    display_name = (
        "加载技能" if tool_name == "load_skill" else display_names.tool_display_name(tool_name)
    )
    return {
        "type": "tool_call",
        "tool_name": tool_name,
        "tool_display_name": display_name,
        "tool_args": {},
        "input": {},
        "tool_id": tool_id,
    }


async def _advance_in_log_scope(stream: AsyncIterator, subagent_log_id: str) -> AsyncIterator:
    while True:
        try:
            with log_context.subagent_scope(subagent_log_id, source="subagent"):
                item = await anext(stream)
        except StopAsyncIteration:
            return
        yield item


def in_subagent_log_scope(stream: AsyncIterator, subagent_log_id: str) -> AsyncIterator:
    """``stream`` with every step run under the sub-agent's audit log; as is without one.

    The scope is entered only while the stream advances (tools execute and persist
    then), never across a ``yield``: the consumer may resume in a copied context,
    where resetting the scope's ContextVar token fails.
    """
    return _advance_in_log_scope(stream, subagent_log_id) if subagent_log_id else stream
