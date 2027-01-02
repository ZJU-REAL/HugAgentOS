"""A user's explicit compaction: the chat ``/compact`` command and ``POST /v1/chats/{chat_id}/compact``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional

from core.foundation.config import settings as config_settings
from core.foundation.db.threads import run_in_session
from core.agent.context import compaction as rules
from core.chat.compaction.coordinator import CompactionCoordinator
from core.chat.compaction.usage_projection import get_chat_context_state
from core.chat.service import ChatService

_ATTRIBUTION_KEYS = ("context_window", "model_name", "model_provider_id")


@dataclass(frozen=True)
class ManualCompaction:
    """``outcome``: the coordinator's (compacted / nothing / busy / failed) or disabled."""

    outcome: str
    tokens_before: Optional[int] = None
    tokens_after: Optional[int] = None


def manual_budget_inputs(chat_service: Any, chat_id: str) -> Dict[str, Any]:
    """Attribute the checkpoint to the model the chat last measured.

    With the same window / model / provider as the last provider measurement,
    the coordinator reuses that exact token count as ``tokens_before`` instead
    of an estimate, and the context meter keeps its window after compaction.
    """
    usage = get_chat_context_state(chat_service, chat_id).get("context_usage") or {}
    return {key: usage[key] for key in _ATTRIBUTION_KEYS if usage.get(key)}


def _load_budget_inputs(db: Any, chat_id: str) -> Dict[str, Any]:
    return manual_budget_inputs(ChatService(db), chat_id)


async def compact_chat_now(
    chat_id: str,
    budget_inputs: Optional[Dict[str, Any]] = None,
    *,
    run_id: str = "",
) -> ManualCompaction:
    """Compact through the shared coordinator, regardless of the trigger ratio.

    Runs as the post-turn phase: no run is writing the history (the REST route
    checks it; ``/compact`` is itself the run), so the persisted snapshot is the
    authoritative history. No token limit is passed, and a history that fits in
    the verbatim tail is summarized whole, because the user asked for it.
    ``run_id`` ties progress events to the ``/compact`` run's stream.
    The checkpoint sets ``notice_pending`` like any other, so the next turn
    emits the usual ``compaction_notice``.
    """
    if not config_settings.settings.compaction.enabled:
        return ManualCompaction(outcome="disabled")
    if budget_inputs is None:
        budget_inputs = await run_in_session(_load_budget_inputs, chat_id)
    coordinator = CompactionCoordinator(chat_id, run_id=run_id)
    await coordinator.compact(
        phase=rules.CompactionPhase.POST_TURN, budget_inputs=dict(budget_inputs), manual=True
    )
    return ManualCompaction(
        outcome=coordinator.outcome,
        tokens_before=coordinator.tokens_before,
        tokens_after=coordinator.tokens_after,
    )
