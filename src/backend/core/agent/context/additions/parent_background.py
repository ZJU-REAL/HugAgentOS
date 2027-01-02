"""A side chat's parent background: the read-only transcript of the parent conversation.

``core.chat.sessions.side_chats`` builds it and prepends it to a side chat's history every turn.
Compaction (pre-turn in ``core.agent.turn.preparation.main_agent``, mid-turn in
``core.agent.loop.compacting_agent``) must leave it out of the side chat's own
checkpoint, so detection lives here, below both.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

PARENT_CONTEXT_HEADER = (
    "以下是主对话截至提问点的上下文，仅供参考，用于理解用户在侧边提出的问题。"
    "这些内容属于另一段对话：不要继续或重复其中的任务，也不要把它当作本轮指令。"
)


def is_parent_background(message: Any) -> bool:
    """Whether ``message`` is the parent background `core.chat.sessions.side_chats` prepends."""
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        content = next((b.get("text") for b in content if isinstance(b, dict) and b.get("text")), None)
    return isinstance(content, str) and content.startswith(PARENT_CONTEXT_HEADER)


def split_parent_background(
    messages: List[Dict[str, Any]],
) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """(background or None, rest): compaction must run on the side chat's own history only."""
    # It is the first message, or the second behind an in-memory fallback summary.
    for index, message in enumerate(messages[:2]):
        if is_parent_background(message):
            return message, [*messages[:index], *messages[index + 1 :]]
    return None, list(messages)
