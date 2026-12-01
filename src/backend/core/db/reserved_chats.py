"""Chat id namespaces owned by a dedicated module surface, not the chat UI.

Such conversations are hidden from ordinary history and search and cannot be
renamed, deleted, forked, shared, rerun or reopened as an ordinary chat. The
namespaces are declared here rather than registered by their module: rows
already in the database must stay out of ordinary history even when the module
that wrote them is switched off.

Enforcement has two choke points; a new ordinary chat surface must go through one:
lookups by id resolve via ``ChatService.get_session`` / ``get_session_with_access``
(which treat reserved ids as nonexistent), and listings apply ``ordinary_chat_filter``.
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy import and_

# Prefix -> display name of the owning surface (used in error messages).
RESERVED_CHAT_NAMESPACES: dict[str, str] = {
    "pa_chat_": "Personal Agent",
}


# Reserved chats that their module runs on the core chat runtime (Personal Agent task
# Workers). Every ordinary chat surface still refuses them; only the runtime seams accept
# them: run admission (``ChatSequencer``), a run's history (``load_session_history``) and
# managed commands (``core.sandbox.commands.store.can_edit``), via
# ``ChatService.get_runtime_session_with_access``.
RUNTIME_CHAT_NAMESPACES: tuple[str, ...] = ("pa_chat_task_",)


# Chats the run journal creates for non-chat agent entry points (batch-job sub-agents,
# ``core.runs.binding.durable_run_binding``): bookkeeping for a run, with no
# conversation of their own. Unlike reserved chats they stay reachable by id — their
# runtime reads them like any chat (approval policy, history) — but no listing shows them.
BACKGROUND_CHAT_PREFIX = "internal_"


# Side chats (``core.chat.side_chats``): hidden child conversations opened from a passage
# of an ordinary chat. Like background run chats they stay reachable by id through normal
# owner access (messages, stream, delete), but no ordinary listing shows them; their
# parent lists them instead. They are not forkable and not shareable.
SIDE_CHAT_PREFIX = "side_"


def side_chat(chat_id: Optional[str]) -> bool:
    return str(chat_id or "").startswith(SIDE_CHAT_PREFIX)


def runtime_chat(chat_id: Optional[str]) -> bool:
    return str(chat_id or "").startswith(RUNTIME_CHAT_NAMESPACES)


def reserved_chat_owner(chat_id: Optional[str]) -> Optional[str]:
    """The owning surface's name when ``chat_id`` is reserved, else None."""
    for prefix, owner in RESERVED_CHAT_NAMESPACES.items():
        if str(chat_id or "").startswith(prefix):
            return owner
    return None


def ordinary_chat_filter(chat_id_column):
    """SQL clause keeping only chats outside every reserved namespace, background run chats
    and side chats."""
    hidden = (*RESERVED_CHAT_NAMESPACES, BACKGROUND_CHAT_PREFIX, SIDE_CHAT_PREFIX)
    return and_(*(~chat_id_column.startswith(prefix) for prefix in hidden))


def reserved_chat_error(chat_id: Optional[str]) -> Optional[str]:
    owner = reserved_chat_owner(chat_id)
    return f"This conversation is managed by {owner}" if owner else None
