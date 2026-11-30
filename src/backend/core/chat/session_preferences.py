"""Conversation preferences a derived chat (fork, side chat) inherits from its source."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Dict, Optional

# These are conversation preferences, not task execution or sharing state.
SESSION_FIELDS = frozenset(
    {
        "agent_id",
        "agent_name",
        "chat_mode",
        "mode_slug",
        "model_name",
        "model_provider_id",
        "thinking",
        "thinking_effort",
    }
)


def inherit_session_preferences(source_metadata: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Deep copy of the source chat's conversation preferences, nothing else."""
    return {
        key: deepcopy(value)
        for key, value in (source_metadata or {}).items()
        if key in SESSION_FIELDS
    }
