"""One chat turn in the background, from the claim of its run to the freed chat.

:func:`_run_turn` is the whole sequence; each step lives in the module it calls.
"""

from __future__ import annotations

import asyncio
import contextlib

from core.chat.worker import inactivity, opening
from core.chat.worker.ending import cancellation, completion, failure
from core.chat.worker.reply import chunks, saving
from core.chat.worker.turn_state import TurnInput, TurnState, TurnTarget
from core.foundation.db.threads import run_db
from core.foundation.harness.registry.slots import SingleSlot
from core.foundation.infra.concurrency.background import spawn
from core.foundation.infra.logging import get_logger
from core.runs import constants as run_constants
from core.runs import control, ownership, tasks
from core.runs.events import writer
from core.runs.journal.types import RunLeaseLost

logger = get_logger(__name__)

# ``core.agent.turn`` is above this package: its host registers the turn it streams.
_workflow = SingleSlot("stream", error="Chat execution workflow is not registered")
register_chat_execution = _workflow.register
stream_chat_workflow = _workflow.call_fn()


def start(
    target: TurnTarget, turn_input: TurnInput, *, name: str, recovering: bool = False
) -> None:
    """Start the worker of a run whose acceptance is committed.

    The database still holds the run as pending, so it stays recoverable if this fails.
    ``recovering``: another worker had claimed the run and is gone.
    """
    tasks.register_run_task(
        target.run_id,
        _run_turn(target, turn_input, recovering=recovering),
        name=f"{name}:{target.run_id}",
    )


async def _run_turn(target: TurnTarget, turn_input: TurnInput, *, recovering: bool = False) -> None:
    turn = TurnState.of(target, turn_input)
    turn.start_worker = start
    owned, claimed_at = await opening.claim_run(turn, recovering=recovering)
    if not owned:
        return
    opening.open_turn(turn)
    checkpoints: asyncio.Task | None = None
    stopped = False
    try:
        await opening.announce_run(turn, claimed_at=claimed_at, recovering=recovering)
        await opening.announce_compaction(turn)
        opening.bind_run_identity(turn)
        # Tool boundaries save the answer at once; this saves the text that streams between them.
        checkpoints = asyncio.create_task(saving.checkpoint_loop(turn))
        workflow = stream_chat_workflow(
            raw_user_message=turn_input.raw_user_message,
            session_messages=turn_input.session_messages,
            user_message=turn_input.effective_user_message,
            context=turn.context,
        )
        if await _consume(turn, workflow):
            await completion.close_stream(turn)
    except asyncio.CancelledError:
        if turn.lease_lost.is_set():
            await cancellation.settle_fenced(turn)
        else:
            stopped = True
            await cancellation.settle_cancelled(turn)
    except RunLeaseLost:
        # A takeover/cancel may race with any journal append.
        await cancellation.settle_fenced(turn)
    except Exception as exc:
        await failure.settle_error(turn, exc)
    finally:
        if checkpoints is not None:
            checkpoints.cancel()
        # After the terminal state, keep the event stream for the full human
        # wait window plus a recovery grace period so late reconnects can replay.
        await writer.expire_stream(turn.run_id)
        turn.lease_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await turn.lease_task
        await run_db(ownership.acknowledge_terminal_writer, turn.run_id)
        # After a stop the chat is the user's: a finished job waits for the end of the next turn.
        if not stopped:
            spawn(_deliver_owed_wakes(turn.chat_id), name=f"job-wake:{turn.chat_id}")


async def _consume(turn: TurnState, workflow) -> bool:
    """Apply every workflow chunk; False once the turn stopped itself (its commit was fenced)."""
    # Close both generators here, on every exit from the loop, before the
    # worker's handlers persist and project the outcome. Otherwise a raise or
    # return out of the loop leaves them to the garbage collector's
    # finaliser, which tears the workflow down later in another task.
    async with (
        contextlib.aclosing(workflow),
        contextlib.aclosing(
            inactivity.with_inactivity_timeout(
                workflow,
                run_constants.INACTIVITY_TIMEOUT_SEC,
                is_activity=lambda item: inactivity.is_chat_run_activity(item, turn.chat_id),
                first_response_timeout=run_constants.FIRST_RESPONSE_TIMEOUT_SEC,
            )
        ) as stream,
    ):
        async for chunk in stream:
            await _ensure_live(turn)
            async with turn.state_lock:
                await chunks.consume_chunk(turn, chunk)
            if turn.stopped:
                return False
    return True


async def _ensure_live(turn: TurnState) -> None:
    """Stop the chunk loop once the run is no longer ours to continue.

    One ownership read serves both this check and the event fence, at most
    once per ``CANCEL_VISIBILITY_SEC``: a held lease implies a live status. Only
    when the lease is gone is the status read, to tell an external terminal
    verdict (the cancellation path, which saves the partial answer) from a
    takeover (fenced, which must not touch the row).
    """
    try:
        await turn.offsets.prove_ownership()
    except RunLeaseLost:
        if await run_db(control.is_run_cancelled, turn.run_id):
            raise asyncio.CancelledError from None
        raise


async def _deliver_owed_wakes(chat_id: str) -> None:
    """The chat may be free now: a background job that finished meanwhile gets its turn."""
    from core.chat.worker.job_wakeup import deliver_owed_wakes  # It starts turns itself.

    try:
        await deliver_owed_wakes(chat_id)
    except Exception:  # noqa: BLE001 - the ended turn is not affected
        logger.warning("job_wake_delivery_failed", chat_id=chat_id, exc_info=True)
