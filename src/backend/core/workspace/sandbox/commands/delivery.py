"""Who delivers a finished command's notice, recorded in the transaction that claims it.

A notice goes to the live run at its next boundary (``reserve_boundary``), or to a follow-up run
that ``core/chat/worker/command_wakeup.py`` starts and retries (everything else here).
"""

import time
from copy import deepcopy

from core.foundation.db.models import ChatRun, ChatSession
from core.foundation.db.models.command import CommandTask
from core.workspace.sandbox.commands import store
from core.workspace.sandbox.commands.context import completion_context
from sqlalchemy import update


def acknowledge(task_ids, run_id):
    with store.SessionLocal() as db:
        db.execute(
            update(CommandTask)
            .where(
                CommandTask.task_id.in_(task_ids),
                CommandTask.notice_status == "reserved",
                CommandTask.notice_run_id == run_id,
            )
            .values(notice_status="delivered", lease_until=0)
        )
        db.commit()


def reserve_boundary(chat_id, user_id, run_id):
    """Persist facts and their receipt together before injecting live context."""
    with store.SessionLocal() as db:
        db.execute(
            update(ChatSession)
            .where(ChatSession.chat_id == chat_id)
            .values(updated_at=ChatSession.updated_at)
        )
        if not store.can_edit(db, chat_id, user_id):
            raise PermissionError("Conversation is not writable")
        rows = (
            db.query(CommandTask)
            .filter_by(chat_id=chat_id, user_id=user_id, notice_status="pending")
            .order_by(CommandTask.task_id)
            .limit(50)
            .all()
        )
        if not rows:
            db.rollback()
            return []
        facts = [store.view(row) for row in rows]
        run = db.get(ChatRun, run_id)
        if (
            run is None
            or run.chat_id != chat_id
            or run.user_id != user_id
            or (run.recovery_snapshot or {}).get("kind") != "chat"
        ):
            raise RuntimeError("Active command recipient has no matching chat recovery context")
        snapshot = deepcopy(run.recovery_snapshot)
        # This is a sideband event inside the active assistant step. A separate
        # ChatMessage would sort AFTER the assistant's preallocated chat_seq.
        snapshot["worker_args"]["session_messages"].extend(
            completion_context(fact) for fact in facts
        )
        run.recovery_snapshot = snapshot
        run.snapshot_version = int(run.snapshot_version or 0) + 1
        for row in rows:
            row.notice_status, row.notice_run_id = "delivered", run_id
            row.delivery_mode = "boundary"
        db.commit()
        return facts


def reserve_on_accept(task_ids, owner):
    def attach(db, run):
        changed = db.execute(
            update(CommandTask)
            .where(CommandTask.task_id.in_(task_ids), CommandTask.notice_status == "pending")
            .values(
                notice_status="reserved",
                notice_run_id=run.run_id,
                delivery_mode="followup",
                owner=owner,
                lease_until=time.time() + 30,
            )
        )
        if changed.rowcount != len(task_ids):
            raise RuntimeError("Command completion was already claimed")

    return attach


def claim_retry(task_id, owner):
    with store.locked(task_id) as (db, row):
        if (
            row.notice_status != "reserved"
            or row.delivery_mode != "followup"
            or row.lease_until > time.time()
        ):
            return None
        row.owner, row.lease_until = owner, time.time() + 30
        return row.notice_run_id


def release_notice(task_id, owner):
    with store.locked(task_id) as (_, row):
        if row.owner == owner and row.notice_status == "reserved":
            row.lease_until = 0
