"""Release the MCP clients a main or direct turn connected while its agent was assembled."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from core.infra.background import spawn

# How long an exit path waits for teardown before leaving it to finish in the
# background. Transport closes can take up to their own timeout (30 s); a
# cancelled or failed turn must not hold its confirmation and end frames for that.
_TEARDOWN_GRACE_S = 2.0

logger = logging.getLogger(__name__)


async def close_turn(turn: Any) -> None:
    """Release the turn's MCP clients, whether or not streaming ever started.

    The clients are bound during assembly, well before the streaming adapter
    exists. A turn cancelled or failing in pre-turn compaction, memory injection
    or intent routing still holds them. Releasing hands the chat's sessions back
    for its next turn; a lease that is never released keeps its session from
    idling out and counts against the user's STDIO cap until the process
    restarts. Safe to call more than once.

    Waits at most ``_TEARDOWN_GRACE_S``; a slower teardown carries on in a
    detached task (MCP sessions are owned by tasks of their own), so the
    caller's cancellation and end frames are never held by a slow transport.
    """
    release = _claim(turn)
    if release is not None:
        await _within_grace(release)


async def close_clients_within_grace(clients: list) -> None:
    """Close clients a turn stops using mid-way (an intent-route mode switch).

    The chat's sessions are only handed back, well inside the grace period, so
    the reassembly that follows reuses them; a slow disconnect of a run-owned
    session finishes in the background instead of delaying the first token.
    """
    if clients:
        await _within_grace(spawn(close_clients_concurrently(clients), name="turn_mcp_close"))


async def _within_grace(release: "asyncio.Task") -> None:
    done, _ = await asyncio.wait({release}, timeout=_TEARDOWN_GRACE_S)
    if not done:
        logger.warning("[turn] MCP teardown still running after %.1fs; continuing in background",
                       _TEARDOWN_GRACE_S)
        return
    release.result()


def close_turn_in_background(turn: Any) -> None:
    """Release a finished turn's MCP clients without holding its end frame.

    Each MCP session is owned by a task of its own, so a detached task may close
    it; nothing of this turn touches the clients after its answer.
    """
    # Claimed now, so the consumer's own exit cleanup does not close inline.
    _claim(turn)


def _claim(turn: Any) -> "asyncio.Task | None":
    """Mark the turn closed and start releasing its clients; None if already claimed.

    The task holds the streaming adapter (and through it the agent) or the client
    list, not the turn itself, so the turn's own context, citations and stream
    buffers are free while a slow transport close runs.
    """
    if turn.closed:
        return None
    turn.closed = True
    if turn.streaming_agent is not None:
        release = turn.streaming_agent.shutdown()
    else:
        clients, turn.mcp_clients = turn.mcp_clients, []
        release = close_clients_concurrently(clients)
    return spawn(release, name="turn_mcp_close")


async def close_clients_concurrently(clients: list) -> None:
    """Close independent MCP clients side by side instead of one after another.

    Each client tears down in a task of its own already; awaiting them together
    costs the slowest disconnect rather than the sum of all of them.
    """
    from core.llm.mcp.manager import close_clients

    if not clients:
        return
    results = await asyncio.gather(
        *(close_clients([client]) for client in clients), return_exceptions=True
    )
    for result in results:
        if isinstance(result, asyncio.CancelledError):
            raise result
