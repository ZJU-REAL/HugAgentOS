"""Translate main-agent model and tool output into chat events."""

from __future__ import annotations

from core.agent_runtime._stream_common import stream_turn_events
from core.agent_runtime.main_state import MainTurn


async def stream_main(turn: MainTurn):
    try:
        # Project initialization is a server-expanded command. The DB row
        # deliberately remains /init; only the live model input is expanded.
        stream_options = (
            {"effective_user_message": turn.user_message}
            if turn.context.get("project_init")
            else {}
        )
        turn.main_stream = turn.streaming_agent.stream(
            turn.session_messages, turn.context, **stream_options
        )
        async for event in stream_turn_events(turn, turn.main_stream, mode="main"):
            yield event
    finally:
        if turn.main_stream is not None:
            await turn.main_stream.aclose()
