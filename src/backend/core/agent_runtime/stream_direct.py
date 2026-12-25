"""Translate direct-agent output while preserving scoped audit context."""

from __future__ import annotations

import core.agent_runtime.events as events
from core.agent_runtime._stream_common import stream_turn_events
from core.agent_runtime.direct_state import DirectTurn


async def _scoped_direct_stream(turn: DirectTurn):
    while True:
        try:
            yield await events._anext_in_subagent_log_scope(
                turn.direct_stream,
                turn.direct_log_id,
            )
        except StopAsyncIteration:
            break


async def stream_direct(turn: DirectTurn):
    # Keep clients alive after a normal first draft so the same agent
    # can continue its ReAct context during ontology repair.
    async for event in stream_turn_events(turn, _scoped_direct_stream(turn), mode="direct"):
        yield event
