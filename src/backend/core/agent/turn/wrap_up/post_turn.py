"""Hand a finished turn to memory and evolution after its meta frame.

The chat worker writes the run's end frame once the workflow generator returns,
so everything here sits between the two frames:

- Memory admission commits a durable outbox row and is awaited before the
  generator returns, as the pipeline requires: once the turn has ended, an
  immediate process exit must not lose the accepted write request. The commit
  runs in a worker thread, never on the event loop.
- Episode assembly only joins evidence that is already stored. It runs as a
  detached task, so the end frame does not wait for its transactions.
"""

from __future__ import annotations

import logging

from core.agent.turn.memory import retrieval
from core.agent.turn.state import Turn
from core.agent.turn.wrap_up import evolution
from core.foundation.db.threads import run_db
from core.foundation.infra.concurrency.background import spawn

logger = logging.getLogger(__name__)


async def finish(turn: Turn) -> None:
    """Admit this turn's memory writes, then start Episode assembly in the background."""
    context, scope = turn.context, turn.memory
    message_id = str(context.get("message_id") or "")
    # No memory is written unless the user opted into memory_write_enabled
    # (first gate; the pipeline has a second one inside).
    if scope.write_enabled:
        logger.info(
            "[memory] schedule post-response: full_response_len=%s, user=%s ws=%s",
            len(turn.full_response or ""),
            scope.user_id,
            scope.workspace_id,
        )
        await run_db(
            retrieval.save_memories_background,
            scope.user_id,
            turn.user_message,
            turn.full_response,
            scope.write_enabled,
            workspace_id=scope.workspace_id,
            chat_id=scope.chat_id,
            scope_user_id=scope.scope_user_id,
            # Lets the pipeline report its real write count back to this turn's
            # settlement instead of the card having to guess one.
            message_id=message_id,
        )
    else:
        logger.debug(
            "[workflow] memory save skipped: write_enabled=False (user=%s)", scope.user_id
        )

    # The response path only bound versions and appended events; joining them
    # into one causal Episode is deliberately deferred to here. Without it the
    # settlement runner parks the memory report on its watchdog before settling.
    # API and benchmark runs are not the account's experience: they leave no Episode.
    if not (context.get("agent_api_scope") or context.get("evaluation_session")):
        spawn(
            evolution.assemble_episode_after_turn(
                message_id=message_id,
                run_id=str(context.get("run_id") or ""),
                chat_id=str(context.get("chat_id") or ""),
                user_id=str(context.get("user_id") or ""),
                objective=turn.user_message,
                agent=turn.streaming_agent,
                memory_task=turn.session_memory.retrieval_task,
                memory_write_enabled=scope.write_enabled,
            ),
            name=f"post_turn_episode:{message_id or context.get('run_id') or ''}",
        )
