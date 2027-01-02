"""The plugins a chat has loaded, kept in ``ChatSession.extra_data``."""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional, Sequence

from core.capabilities.plugins.progressive_loading.cloud_selection import cloud_sticky_selection
from core.foundation.db import engine
from core.foundation.db.json_merge import merge_json
from core.foundation.db.models import ChatSession
from core.foundation.db.repository.chat import read_chat_extra_data
from core.foundation.db.write_locks import reserve_sqlite_writer

logger = logging.getLogger(__name__)

_ACTIVATED_KEY = "activated_plugins"


def load_activated_plugin_slugs(
    chat_id: Optional[str],
    load_extra_data: Optional[Callable[[], Dict[str, Any]]] = None,
) -> List[str]:
    """Read sticky activation tokens (installation ids; legacy slugs accepted).

    Newly written values are exact ``InstalledPlugin.install_id`` strings. Older
    chat rows hold slugs, which stay readable so an already-loaded plugin does
    not disappear mid-conversation.

    ``load_extra_data`` returns the chat's ``ChatSession.extra_data`` from the
    caller's per-turn read; without it the row is read here. A failed read
    yields no tokens, either way.
    """
    if not chat_id:
        return []
    try:
        data = load_extra_data() if load_extra_data else read_chat_extra_data(chat_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[plugin-loader] activated list read failed: %s", exc)
        return []
    slugs = (data or {}).get(_ACTIVATED_KEY) or []
    return [str(s) for s in slugs if isinstance(s, str) and s.strip()]


def record_plugin_activation(
    chat_id: Optional[str], install_ids: Sequence[str], *, user_id: Optional[str] = None
) -> None:
    """Append exact installation ids to the chat's sticky list (idempotent)."""
    if not chat_id or not install_ids:
        return
    if user_id:
        scoped = cloud_sticky_selection(install_ids, user_id=user_id, allow_aliases=True)
        aliases = {
            alias: row.install_id
            for row in scoped
            for alias in (row.install_id, row.key, row.payload.get("cloud_install_id"))
        }
        install_ids = [aliases.get(item, item) for item in install_ids]
    try:
        with engine.SessionLocal() as db:
            # Plugins loaded side by side in one turn each add to the list; the rest of the
            # document (plan progress, preferences) belongs to other writers.
            reserve_sqlite_writer(db)
            row = (
                db.query(ChatSession)
                .filter(ChatSession.chat_id == chat_id)
                .with_for_update()
                .first()
            )
            if row is None:
                return
            current = [
                s for s in ((row.extra_data or {}).get(_ACTIVATED_KEY) or []) if isinstance(s, str)
            ]
            added = [i for i in dict.fromkeys(install_ids) if i and i not in current]
            if not added:
                return
            merge_json(
                db,
                ChatSession.extra_data,
                ChatSession.chat_id == chat_id,
                {_ACTIVATED_KEY: current + added},
            )
            db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[plugin-loader] activation persist failed: %s", exc)
