"""How long a turn waits for memory retrieval, per the active agent profile."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional

from core.llm.factory.turn_inputs import TurnInputs

logger = logging.getLogger(__name__)


async def memory_budget_ms(context: Dict[str, Any], inputs: TurnInputs) -> Optional[int]:
    """How long this turn's task type waits for memory, per its orchestration profile.

    Resolved before the agent is built because retrieval starts first; the
    profile is a turn input, so assembly reuses the same resolution. Read off
    the event loop. The built-in profile carries the deployment default, so this
    changes nothing until a published profile deliberately does.

    Never raises: retrieval sits on the user's critical path, and an orchestration
    lookup must not be able to fail a turn (``None`` keeps the deployment default).
    """
    try:
        profile = await asyncio.to_thread(
            inputs.orchestration_profile,
            str(context.get("chat_mode") or "chat"),
            str(context.get("user_id") or ""),
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("[memory] profile budget unavailable: %s", exc)
        return None
    return profile.memory_budget_ms
