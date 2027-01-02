"""Permission gates and design choices a tool call waits on.

``gate.gate`` is where a tool call enters: it returns None to go ahead, else what the model reads
instead. ``pending`` joins calls that ask the same thing and waits for the answer; ``state`` is
this process's open questions; ``shared`` is what API workers read and decide; ``messages`` is
the wording for the model.
"""

from core.agent.interaction.confirmation.gate import gate, pick
from core.agent.interaction.confirmation.shared import (
    get_all_pending_shared,
    pending_by_chat_shared,
    set_decision_shared,
)
from core.agent.interaction.confirmation.state import allow_session, get_ui_queue, has_pending

__all__ = [
    "allow_session",
    "gate",
    "get_all_pending_shared",
    "get_ui_queue",
    "has_pending",
    "pending_by_chat_shared",
    "pick",
    "set_decision_shared",
]
