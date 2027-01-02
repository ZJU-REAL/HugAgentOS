"""Wake the claim loops when there may be something to claim, instead of having them ask the database.

Two loops claim work: the Router takes Triggers into Turns (``TURNS_SIGNAL``), the worker takes queued
tasks into Assignments (``TASKS_SIGNAL``). What can give them something to do is always a committed row,
so the announcement comes from the commit and not from each place that writes, as in
``conversation.live``. ``core.foundation.infra.change_signal`` carries it to every process.

What no commit announces is found by the loops' own look every few seconds: a lease that ran out
because its process died, and an account that got its permission back.
"""
import logging

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from core.foundation.infra import change_signal
from personal_agent.constants import TASKS_SIGNAL, TURNS_SIGNAL
from personal_agent.identity.config import concurrency
from personal_agent.models import (
    PersonalAgent, PersonalAssignment, PersonalFrontTurn, PersonalMessageInbox, PersonalMessageTask, PersonalWorkItem,
)

log = logging.getLogger(__name__)


def _status_changed(row, new):
    # A new row's status may come from the column default, which leaves no history.
    return new or inspect(row).attrs.status.history.has_changes()


def _trigger(row, new):
    return (TURNS_SIGNAL,) if _status_changed(row, new) and row.status == "pending" else ()


def _turn(row, new):
    """The owner's next Turn may start once this one ended."""
    return (TURNS_SIGNAL,) if _status_changed(row, new) and row.status != "running" else ()


def _task(row, new):
    return (TASKS_SIGNAL,) if _status_changed(row, new) and row.status == "queued" else ()


def _assignment(row, new):
    """It ended: the owner has a free slot."""
    return (TASKS_SIGNAL,) if _status_changed(row, new) and row.status != "running" else ()


def _agent(row, new):
    """Paused agents hold work back, and the owner sets how many tasks run at once."""
    if _status_changed(row, new): return TURNS_SIGNAL, TASKS_SIGNAL
    before = inspect(row).attrs.config.history.deleted
    return (TASKS_SIGNAL,) if before and concurrency(before[0]) != concurrency(row.config) else ()


# A new instruction can turn a queued task into a follow-up, which may take the extra slot.
_KEYS = {
    PersonalMessageInbox: _trigger, PersonalFrontTurn: _turn, PersonalWorkItem: _task,
    PersonalAssignment: _assignment, PersonalAgent: _agent, PersonalMessageTask: lambda _row, _new: (TASKS_SIGNAL,),
}


@event.listens_for(Session, "after_flush")
def _collect(session, _context):
    try:
        for rows, new in ((session.new, True), (session.dirty, False)):
            for row in rows:
                keys = _KEYS.get(type(row))
                for key in keys(row, new) if keys else ():
                    change_signal.announce_on_commit(session, key)
    except Exception as exc:  # noqa: BLE001 - the loops look again soon; a missed signal must never fail the write
        log.warning("Personal claim signal failed (%s)", type(exc).__name__)
