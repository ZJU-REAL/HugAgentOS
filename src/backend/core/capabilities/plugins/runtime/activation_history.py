"""Progressive plugin runtime: activation history."""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

_ACTIVATED_KEY = "activated_plugins"


from core.capabilities.plugins.runtime import sticky_selection as plugin_sticky_selection


def load_activated_plugin_slugs(
    chat_id: Optional[str],
    load_extra_data: Optional[Callable[[], Dict[str, Any]]] = None,
) -> List[str]:
    """Read sticky activation tokens (installation ids; legacy slugs accepted).

    The historical function name is kept because it is internal and widely
    referenced, but newly written values are exact ``InstalledPlugin.install_id``
    strings. Existing chat rows containing slugs remain readable so an
    already-loaded plugin does not disappear mid-conversation after upgrade.

    ``load_extra_data`` returns the chat's ``ChatSession.extra_data`` from the
    caller's per-turn read; without it the row is read here. A failed read
    yields no tokens, either way.
    """
    if not chat_id:
        return []
    try:
        if load_extra_data is not None:
            data = load_extra_data()
        else:
            from core.db.repository.chat import read_chat_extra_data

            data = read_chat_extra_data(chat_id)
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
        scoped = plugin_sticky_selection._cloud_sticky_selection(
            install_ids, user_id=user_id, allow_aliases=True
        )
        aliases = {
            alias: row.install_id
            for row in scoped
            for alias in (row.install_id, row.key, row.payload.get("cloud_install_id"))
        }
        install_ids = [aliases.get(item, item) for item in install_ids]
    try:
        from core.db.engine import SessionLocal
        from core.db.models import ChatSession
        from sqlalchemy.orm.attributes import flag_modified

        with SessionLocal() as db:
            row = db.query(ChatSession).filter(ChatSession.chat_id == chat_id).first()
            if row is None:
                return
            data = dict(row.extra_data or {})
            current = [s for s in (data.get(_ACTIVATED_KEY) or []) if isinstance(s, str)]
            added = False
            for install_id in install_ids:
                if install_id and install_id not in current:
                    current.append(install_id)
                    added = True
            if not added:
                return
            data[_ACTIVATED_KEY] = current
            row.extra_data = data
            flag_modified(row, "extra_data")
            db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[plugin-loader] activation persist failed: %s", exc)
