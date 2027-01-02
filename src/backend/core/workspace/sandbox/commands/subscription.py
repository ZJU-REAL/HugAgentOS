"""Authenticated snapshot-and-tail subscription for ordinary-chat wake events."""

import asyncio
import json

from core.foundation.auth.backend import get_current_user, security
from core.foundation.db.models import ChatRun
from core.foundation.db.models.command import CommandTask
from core.workspace.sandbox.commands import store
from core.workspace.sandbox.commands.events import get_command_events
from core.workspace.sandbox.constants import COMMAND_EVENTS_MAX
from fastapi import HTTPException

HEARTBEAT_SECONDS = 15


def require_edit(chat_id, user_id):
    with store.SessionLocal() as db:
        if not store.can_edit(db, chat_id, user_id):
            raise HTTPException(404, "Conversation not found")


async def authorize(request, chat_id, expected_user=None):
    user = await get_current_user(request, await security(request))
    if user.api_key_id or user.public_chat_visitor:
        raise HTTPException(403, "Command events require an account session")
    if expected_user is not None and user.user_id != expected_user:
        raise HTTPException(401, "Account identity changed")
    await asyncio.to_thread(require_edit, chat_id, user.user_id)
    return user.user_id


def snapshot(chat_id, user_id):
    with store.SessionLocal() as db:
        rows = (
            db.query(ChatRun.run_id, ChatRun.created_at)
            .join(CommandTask, CommandTask.notice_run_id == ChatRun.run_id)
            .filter(
                CommandTask.chat_id == chat_id,
                CommandTask.user_id == user_id,
                CommandTask.delivery_mode == "followup",
                CommandTask.notice_status.in_(("reserved", "delivered")),
                ChatRun.chat_id == chat_id,
                ChatRun.user_id == user_id,
                # Launched; asked by a key, because an old row may hold a JSON null.
                ChatRun.recovery_snapshot["kind"].as_string().isnot(None),
            )
            .distinct()
            .order_by(ChatRun.created_at.desc(), ChatRun.run_id.desc())
            .limit(COMMAND_EVENTS_MAX)
            .all()
        )
        return [run.run_id for run in rows]


def frame(run_ids):
    return (
        "data: "
        + json.dumps({"type": "command_runs", "run_ids": list(dict.fromkeys(run_ids))})
        + "\n\n"
    )


async def subscribe(request, chat_id, user_id):
    events = get_command_events()
    # Capture first: a concurrent publish is in the snapshot, the tail, or both.
    cursor = await events.tail(user_id, chat_id)
    runs = await asyncio.to_thread(snapshot, chat_id, user_id)
    try:
        await authorize(request, chat_id, user_id)
        yield frame(runs)
        while True:
            cursor, runs, resync = await events.wait(
                user_id, chat_id, cursor, timeout=HEARTBEAT_SECONDS
            )
            await authorize(request, chat_id, user_id)
            if resync:
                runs = await asyncio.to_thread(snapshot, chat_id, user_id)
                await authorize(request, chat_id, user_id)
            yield frame(runs) if runs else ": keepalive\n\n"
    except HTTPException:
        return
