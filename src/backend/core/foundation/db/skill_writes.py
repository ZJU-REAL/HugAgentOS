"""Report every committed write to ``admin_skills``, whoever made it, for publication.

Every ORM write passes ``before_flush`` (row writes) or ``do_orm_execute`` (bulk
statements). The touched ids are published once the transaction commits, on a
background worker so the writer does not wait for object storage; a rollback
publishes nothing. Writes that bypass the ORM report their ids with ``write.rewritten``,
and ``publish.reconcile`` repairs anything missed.

Registered with the models, so that a script or the command line publishes too.
"""

from __future__ import annotations

from core.foundation.db.revisions.revision_commit import table_name
from sqlalchemy import event
from sqlalchemy.orm import Session

_IDS = "_skill_store_ids"
_ALL = "_skill_store_all"
_COMMITTED = "_skill_store_committed"
_TABLE = "admin_skills"


def queue(session, skill_ids) -> None:
    """Publish ``skill_ids`` when ``session``'s transaction commits (writes the
    flush hook cannot see, such as Core statements)."""
    session.info.setdefault(_IDS, set()).update(skill_ids)


def _skill_ids(objects) -> set[str]:
    return {
        str(o.skill_id) for o in objects if table_name(o) == _TABLE and getattr(o, "skill_id", None)
    }


@event.listens_for(Session, "before_flush")
def _collect(session, _flush_context, _instances) -> None:
    touched = (
        _skill_ids(session.new)
        | _skill_ids(session.deleted)
        | _skill_ids(o for o in session.dirty if table_name(o) == _TABLE and session.is_modified(o))
    )
    if touched:
        queue(session, touched)


@event.listens_for(Session, "do_orm_execute")
def _collect_bulk(state) -> None:
    if not (state.is_update or state.is_delete):
        return
    mapper = state.bind_mapper
    if mapper is not None and mapper.local_table.name == _TABLE:
        state.session.info[_ALL] = True


@event.listens_for(Session, "after_commit")
def _committed(session) -> None:
    session.info[_COMMITTED] = True


@event.listens_for(Session, "after_rollback")
def _rolled_back(session) -> None:
    session.info[_COMMITTED] = False


@event.listens_for(Session, "after_transaction_end")
def _publish(session, transaction) -> None:
    """Publish once the outermost transaction ends committed.

    Savepoints commit and roll back inside it; only the outer outcome counts. A
    rolled-back savepoint may leave ids of rows it did not change, which only
    costs a no-op publication.
    """
    if transaction.parent is not None:
        return
    from core.capabilities.skills.store.hooks import submit

    committed = session.info.pop(_COMMITTED, False)
    ids = session.info.pop(_IDS, None)
    everything = session.info.pop(_ALL, False)
    if not committed:
        return
    if everything:
        submit(None, wait=True)
    elif ids:
        submit(ids)
