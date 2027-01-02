"""Start the follow-up turn that delivers a finished background command to its chat.

Database work runs off the event loop.
"""

import asyncio
import logging
import uuid

from core.chat.admission.sequencer import ChatBusyError, ChatSequencer
from core.chat.admission.session_context import load_accepted_messages
from core.chat.service import ChatService
from core.chat.worker.launch import start_run
from core.chat.worker.turn_state import TurnInput
from core.foundation.db.models import ChatRun, ChatSession
from core.foundation.db.models.command import CommandTask
from core.workspace.sandbox.commands import delivery, events, store
from core.workspace.sandbox.commands.context import completion_metadata, notice_text
from sqlalchemy import update

logger = logging.getLogger(__name__)


def prepare(rows, owner):
    first = rows[0]
    with store.SessionLocal() as db:
        chat = db.get(ChatSession, first["chat_id"])
        if not store.can_edit(db, first["chat_id"], first["user_id"]):
            db.execute(
                update(CommandTask)
                .where(CommandTask.task_id.in_([r["task_id"] for r in rows]))
                .values(notice_status="consumed")
            )
            db.commit()
            return None
        if ChatSequencer(db).get_active_run(chat.chat_id):
            return None
        source = db.get(ChatRun, first["source_run_id"]) if first["source_run_id"] else None
        if source is None or not source.recovery_snapshot:
            return None
        context = source.recovery_snapshot["worker_args"]["context"]
        prompt = notice_text(rows)
        accepted = ChatSequencer(db).accept_main_run(
            chat_id=chat.chat_id,
            user_id=first["user_id"],
            user_content=prompt,
            user_extra_data={
                "hidden_in_chat": True,
                "system_wake": "command_finish",
                **completion_metadata(prompt, "harness:command_completion"),
            },
            request_payload={
                "kind": "chat",
                "wake_reason": "command_finish",
                "chat_id": chat.chat_id,
                "chat_mode": context["chat_mode"],
                "enable_thinking": context["enable_thinking"],
            },
            on_accept=delivery.reserve_on_accept([r["task_id"] for r in rows], owner),
        )
        return accepted.run.run_id


def load_launch(run_id):
    with store.SessionLocal() as db:
        rows = db.query(CommandTask).filter_by(notice_run_id=run_id, notice_status="reserved").all()
        if not rows:
            return None
        run = db.get(ChatRun, run_id)
        if run is None:
            raise RuntimeError("Completion run disappeared")
        if run.recovery_snapshot:
            facts = [store.view(r) for r in rows]
            db.expunge(run)
            return facts, run, None, None
        source = db.get(ChatRun, rows[0].source_run_id)
        if source is None or not source.recovery_snapshot:
            raise RuntimeError("Original run context unavailable")
        args = source.recovery_snapshot["worker_args"]
        history = load_accepted_messages(ChatService(db), run)
        facts = [store.view(r) for r in rows]
        db.expunge(run)
        return facts, run, history, args


async def launch(run_id):
    prepared = await asyncio.to_thread(load_launch, run_id)
    if prepared is None:
        return
    rows, run, history, args = prepared
    if args is not None:
        prompt = notice_text(rows)
        await start_run(
            run, TurnInput(history, prompt, prompt, args["context"], args.get("model_name"))
        )
    await events.get_command_events().publish(run.user_id, run.chat_id, run_id)
    await asyncio.to_thread(delivery.acknowledge, [r["task_id"] for r in rows], run_id)


async def dispatch():
    owner = uuid.uuid4().hex
    after = None
    while True:
        rows = await asyncio.to_thread(store.pending_notices, after=after)
        if not rows:
            return
        await dispatch_batch(rows, owner)
        after = rows[-1]["task_id"]


async def dispatch_batch(batch, owner):
    groups = {}
    for row in batch:
        if row["notice_status"] == "reserved":
            claimed = await asyncio.to_thread(delivery.claim_retry, row["task_id"], owner)
            if claimed:
                try:
                    await launch(claimed)
                except Exception:
                    await asyncio.to_thread(delivery.release_notice, row["task_id"], owner)
                    logger.exception("Command follow-up retained task=%s", row["task_id"])
            continue
        groups.setdefault((row["chat_id"], row["user_id"], row["source_run_id"]), []).append(row)
    for rows in groups.values():
        try:
            run_id = await asyncio.to_thread(prepare, rows, owner)
            if run_id:
                await launch(run_id)
        except ChatBusyError:
            continue
        except Exception:
            for row in rows:
                await asyncio.to_thread(delivery.release_notice, row["task_id"], owner)
            logger.exception("Command notification retained chat=%s", rows[0]["chat_id"])
