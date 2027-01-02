"""Lifetime and fault handling for owned non-chat agent runs."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from typing import Any, Mapping, Optional

from core.foundation.db.constants import BACKGROUND_CHAT_PREFIX
from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import ChatSession
from core.foundation.db.threads import run_db
from core.foundation.observability.log_context import current_message_id
from core.foundation.infra.logging import run_id_var
from core.agent.context.budget.admission import request_admission_scope
from core.runs.journal.context_stop import ContextBudgetJournal
from core.runs.journal.run_journal import RunJournal
from core.runs.journal.types import DurableRunBinding, RunJournalError, RunLeaseLost
from core.runs.lease import renewal_interval, renewing
from core.runs.tool_effects.errors import find_tool_outcome_unknown
from sqlalchemy.orm import sessionmaker


def _ensure_chat(
    session_factory: sessionmaker, chat_id: str, *, user_id: str, title: str
) -> None:
    with session_factory() as db:
        session = db.get(ChatSession, chat_id)
        if session is None:
            db.add(ChatSession(chat_id=chat_id, user_id=user_id, title=title))
            db.commit()
        elif session.user_id != user_id:
            raise RunJournalError("durable run chat belongs to another user")


@asynccontextmanager
async def durable_run_binding(
    *,
    user_id: str,
    chat_id: Optional[str],
    kind: str,
    external_id: str,
    request_payload: Optional[Mapping[str, Any]] = None,
    recovery_snapshot: Optional[Mapping[str, Any]] = None,
    session_factory: sessionmaker = SessionLocal,
    lease_seconds: int = 300,
):
    """Give non-chat Agent entry points the same durable run/heartbeat contract."""
    bound = DurableRunBinding(
        run_id=f"run_{uuid.uuid4().hex}",
        owner=f"{kind}:{uuid.uuid4().hex}",
        chat_id=str(chat_id or f"{BACKGROUND_CHAT_PREFIX}{uuid.uuid4().hex[:24]}"),
    )
    message_id = f"msg_{uuid.uuid4().hex}"
    journal = RunJournal(session_factory)
    identity = {"kind": kind, "external_id": external_id}

    def admit() -> None:
        _ensure_chat(session_factory, bound.chat_id, user_id=user_id, title=f"{kind} run")
        journal.accept(
            run_id=bound.run_id,
            message_id=message_id,
            chat_id=bound.chat_id,
            user_id=user_id,
            request_payload={**identity, **(request_payload or {})},
            recovery_snapshot={**identity, **(recovery_snapshot or {})},
        )
        if not journal.claim(bound.run_id, owner=bound.owner, lease_seconds=lease_seconds):
            raise RunLeaseLost(bound.run_id)

    def renew() -> bool:
        return journal.renew(bound.run_id, owner=bound.owner, lease_seconds=lease_seconds)

    await run_db(admit)
    worker_task = asyncio.current_task()
    if worker_task is None:  # pragma: no cover - async context always has a task
        raise RuntimeError("durable run binding has no asyncio task")

    async with renewing(
        renew, renewal_interval(lease_seconds, floor=1.0), on_lost=worker_task.cancel
    ) as lost:
        # The bound work runs in this very task: scope it to the run like a registered run task.
        run_scope = run_id_var.set(bound.run_id)
        # Call logs join the run through its message id; without it the task monitor sees no tools.
        message_scope = current_message_id.set(message_id)
        try:
            with request_admission_scope(
                context={"run_id": bound.run_id, "journal_owner": bound.owner},
            ) as admission:
                try:
                    yield bound
                    if lost.is_set():
                        raise RunLeaseLost(bound.run_id)
                    admission.check()
                except asyncio.CancelledError:
                    if not lost.is_set():
                        await run_db(
                            journal.complete,
                            bound.run_id,
                            owner=bound.owner,
                            status="cancelled",
                            failure_reason=f"{kind} invocation cancelled",
                        )
                    raise
                except Exception as exc:
                    await run_db(_settle_failure, journal, bound, admission, exc)
                    raise
                else:
                    await run_db(
                        journal.complete, bound.run_id, owner=bound.owner, status="completed"
                    )
        finally:
            run_id_var.reset(run_scope)
            current_message_id.reset(message_scope)


def _settle_failure(journal: RunJournal, bound: DurableRunBinding, admission, exc) -> None:
    """Record why the bound work ended: a context budget, an unknown tool outcome, or an error."""
    unknown = find_tool_outcome_unknown(exc)
    if admission.stopped is not None:
        ContextBudgetJournal(journal.sessions).pause_context(
            {"run_id": bound.run_id, "journal_owner": bound.owner},
            admission.stopped,
            admission.checkpoint,
        )
    elif unknown is not None:
        journal.needs_attention(
            bound.run_id,
            owner=bound.owner,
            reason=f"tool outcome pending policy recovery: {unknown}",
        )
    else:
        journal.complete(
            bound.run_id,
            owner=bound.owner,
            status="failed",
            failure_reason=f"{type(exc).__name__}: {exc}"[:2000],
        )
