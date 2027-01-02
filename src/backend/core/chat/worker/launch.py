"""Start the worker of an accepted run: every entry that puts a turn into a chat ends here."""

from __future__ import annotations

import asyncio

import core.foundation.db.engine as engine
from core.chat.admission.sequencer import ChatSequencer
from core.chat.worker import lifecycle
from core.chat.worker.turn_state import TurnInput, TurnTarget
from core.foundation.db.models import ChatRun
from core.foundation.db.threads import run_in_session
from core.foundation.infra.logging import get_logger
from core.foundation.infra.time import utc_now
from core.runs.journal.snapshot_json import snapshot_value
from sqlalchemy import case

logger = get_logger(__name__)


async def start_run(run: ChatRun, turn_input: TurnInput) -> ChatRun:
    """Launch the turn of a run ``ChatSequencer`` accepted; free its chat again if that fails.

    Acceptance (user message + pending run) is committed before this is called, so a
    process that dies in between leaves a run recovery can settle, not a lost request.
    """
    try:
        if run.status != "pending":
            raise ValueError("the accepted run was launched already")
        await asyncio.to_thread(_store_input, run.run_id, turn_input)
        lifecycle.start(
            TurnTarget(
                run.run_id, run.chat_id, run.user_id, run.message_id, run.assistant_chat_seq
            ),
            turn_input,
            name="chat_run",
        )
    except BaseException as exc:
        await run_in_session(_abandon, run.run_id, str(exc) or type(exc).__name__)
        raise
    logger.info("chat_run_started", run_id=run.run_id, chat_id=run.chat_id, user_id=run.user_id)
    return run


def _store_input(run_id: str, turn_input: TurnInput) -> None:
    """Store what a replacement worker would start from."""
    with engine.SessionLocal() as db:
        stored = (
            db.query(ChatRun)
            .filter(ChatRun.run_id == run_id, ChatRun.status == "pending")
            .update(
                {
                    ChatRun.recovery_snapshot: snapshot_value(db, turn_input.recovery_snapshot()),
                    ChatRun.snapshot_version: case(
                        (ChatRun.snapshot_version > 0, ChatRun.snapshot_version), else_=1
                    ),
                    ChatRun.updated_at: utc_now(),
                },
                synchronize_session=False,
            )
        )
        if not stored:
            raise ValueError("accepted_run is no longer pending")
        db.commit()


def _abandon(db, run_id: str, reason: str) -> None:
    ChatSequencer(db).abandon_pending_run(run_id, reason=reason)
