"""Runs moved along without a worker or the chat sequencer, for tests about something else."""

from core.chat.worker import launch
from core.chat.worker.turn_state import TurnInput
from core.foundation.db.models import ChatRun
from core.foundation.infra.time import utc_now
from core.runs import ownership


async def launch_unsequenced_run(*, chat_id, user_id, request_payload=None, **turn_input):
    """A chat run that holds no writer slot and has no assistant row yet."""
    accepted = ownership.create_run_record(
        chat_id=chat_id, user_id=user_id, request_payload=dict(request_payload or {})
    )
    return await launch.start_run(accepted, TurnInput(**turn_input))


def start_accepted_run(db, run_id):
    """The state a worker's claim leaves, without a lease."""
    run = db.get(ChatRun, run_id)
    assert run.status == "pending"
    run.status, run.started_at = "running", utc_now()
    db.commit()


def end_live_run(db, run_id, status="completed"):
    """The state a finished worker leaves: a verdict, and the chat free for the next run."""
    run = db.get(ChatRun, run_id)
    assert run.status in ("pending", "running")
    run.status, run.writer_slot, run.completed_at = status, None, utc_now()
    db.commit()


def add_checkpoint(
    svc, chat_id, *, summary_text, replacement_history, covered_seq=None, **manifest
):
    """Compact a chat to the given history, through the lease a real compaction takes."""
    snapshot = svc.acquire_compaction_snapshot(chat_id, owner="test", lease_seconds=60)
    assert snapshot is not None and covered_seq in (None, snapshot.covered_seq)
    return svc.commit_compaction_checkpoint(
        snapshot,
        owner="test",
        summary_text=summary_text,
        replacement_history=replacement_history,
        replacement_manifest=manifest.get("replacement_manifest") or {},
    )
