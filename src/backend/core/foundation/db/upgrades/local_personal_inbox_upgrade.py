"""The data half of ``ce_0037_personal_router`` for local databases that never run Alembic."""

from __future__ import annotations

import json
from typing import Any

from core.foundation.db.upgrades._sqlite_ddl import column_names
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

INBOX = "personal_message_inbox"


def inbox_kind(payload: dict) -> str:
    """The Trigger kind an old inbox row stood for (same rule as ``ce_0037``)."""
    kind = payload.get("kind")
    if kind in ("heartbeat", "bootstrap"):
        return kind
    if kind == "task_event":
        return "session_run" if payload.get("event") == "session_run_finished" else "task_result"
    return "message"


def _json(value: Any) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def reconcile_local_personal_inbox(bind: Engine) -> dict[str, list[str]]:
    report: dict[str, list[str]] = {"requeued": [], "kinds": []}
    with bind.begin() as connection:
        if not inspect(connection).has_table(INBOX):
            return report
        if not {"kind", "chat_id", "turn_id"} <= column_names(connection, INBOX):
            return report
        connection.execute(
            text(
                "UPDATE personal_message_inbox SET chat_id = (SELECT chat_id FROM chat_messages "
                "WHERE chat_messages.message_id = personal_message_inbox.message_id) WHERE chat_id IS NULL"
            )
        )
        requeued = connection.execute(
            text(
                "UPDATE personal_message_inbox SET status = 'pending' "
                "WHERE turn_id IS NULL AND status IN ('responding', 'routing', 'claimed')"
            )
        ).rowcount
        if requeued:
            report["requeued"].append(f"{INBOX}:{requeued}")

        changes = [
            {"message_id": message_id, "kind": kind}
            for message_id, payload in connection.execute(
                text(
                    "SELECT message_id, payload FROM personal_message_inbox WHERE kind = 'message'"
                )
            )
            if (kind := inbox_kind(_json(payload))) != "message"
        ]
        if changes:
            connection.execute(
                text(
                    "UPDATE personal_message_inbox SET kind = :kind WHERE message_id = :message_id"
                ),
                changes,
            )
            report["kinds"].append(f"{INBOX}:{len(changes)}")
    return report


__all__ = ["inbox_kind", "reconcile_local_personal_inbox"]
