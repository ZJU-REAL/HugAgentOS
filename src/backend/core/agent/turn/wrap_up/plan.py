"""Leave a finished turn's plan in its final state."""

from __future__ import annotations

from typing import Any, AsyncIterator, Dict

import core.chat.plans.progress as plan_progress
from core.agent.tools.plan_update import close_plan_at_turn_end
from core.agent.turn.state import MainTurn
from core.foundation.db.threads import run_db


async def settle(turn: MainTurn) -> AsyncIterator[Dict[str, Any]]:
    """Close the plan unless a job goes on with it, showing it when that changed it."""
    if not turn.last_plan:
        return
    chat_id = str(turn.context.get("chat_id") or "")
    if turn.full_response and not turn.warnings:
        closed = close_plan_at_turn_end(
            turn.last_plan,
            wrapped_up=turn.plan_wrapped_up,
            job_live=bool(chat_id) and await run_db(plan_progress.chat_has_live_job, chat_id),
        )
        if closed:
            await run_db(plan_progress.save_plan_progress, chat_id, closed)
            yield {"type": "plan_update", **closed}
    # After the update was shown: this clears the plan bar for good.
    await run_db(plan_progress.settle_unless_job_live, chat_id)
