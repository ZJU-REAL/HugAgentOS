"""Tell the model that the chat was moved to another project.

The project itself is part of the system prompt and always current. The conversation after it
may still say otherwise ("no project is attached"), and a model tends to believe its own latest
words. So the first user message after a move carries a notice. It is stored on that message, and
every replay renders the same text at the same place.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from core.agent.context.compaction import is_compact_command
from core.chat.constants import PROJECT_MOVE_KEY
from core.foundation.db.json_merge import merge_json
from core.foundation.db.models import ChatSession
from core.foundation.harness.context_items import wrap_reminder


def pending(session: Optional[ChatSession], message: str) -> Optional[dict]:
    """The move the chat has not told the model about yet; ``/compact`` is no turn to tell it in."""
    move = ((session.extra_data if session is not None else None) or {}).get(PROJECT_MOVE_KEY)
    return move if isinstance(move, dict) and not is_compact_command(message) else None


def record(db, where: Any, project_name: Optional[str]) -> None:
    merge_json(db, ChatSession.extra_data, where, {PROJECT_MOVE_KEY: {"name": project_name}})


def told(db, chat_id: str) -> None:
    merge_json(
        db, ChatSession.extra_data, ChatSession.chat_id == chat_id, {}, remove=(PROJECT_MOVE_KEY,)
    )


def with_notice(message: str, move: Any) -> str:
    if not isinstance(move, Mapping):
        return message
    name = str(move.get("name") or "")
    now = f"当前会话已移动到项目「{name}」下" if name else "当前会话已移出项目，现在不属于任何项目"
    notice = wrap_reminder(
        f"{now}。此前对话里关于所属项目、项目文件夹和项目指令的说法"
        "都是移动前的情况，请以这条提示和系统提示中的项目信息为准。之前聊过的其他内容仍然有效。"
    )
    return f"{notice}\n\n{message}"
