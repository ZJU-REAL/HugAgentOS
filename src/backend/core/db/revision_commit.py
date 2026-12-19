"""Revision bumps written as the last statement of the transaction that earns them.

A write that changes watched configuration only marks the revisions it moves
(:func:`mark`); the new tokens are upserted just before the outermost commit,
after the transaction's own pending changes are flushed. The revision row is
therefore locked only between that upsert and the commit, always as the
transaction's last lock: revoking writes do not queue behind one another's
whole transactions, and a transaction that holds a revision row never waits for
a row lock another transaction holds (no lock-order deadlock on PostgreSQL).
Several revisions of one transaction are written in key order.

A rolled-back transaction writes nothing. A rolled-back savepoint keeps the
marks of its outer transaction, so at worst one revision moves needlessly.

Revisions that follow ORM writes to tables declare them with :func:`watch`; one
listener pair walks each flush and each write statement once and marks every
revision a touched table belongs to. Writes the listeners cannot see (statements
on a ``Connection``, rows of shared tables) call :func:`mark` themselves.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, Iterator, Mapping, Optional

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from core.db import config_revision

_PENDING = "_revision_bumps_pending"
_WRITTEN = "_revision_bumps_written"
_on_commit: dict[str, list[Callable[[], None]]] = {}


@dataclass(frozen=True)
class Watch:
    """Which writes to one table move a revision.

    ``columns`` limits updates to those columns, ``ignored`` exempts
    presentation-only columns; with neither, every update counts. Deletes always
    count. ``inserts`` is False where a new row never changes what the revision covers.
    """

    columns: frozenset[str] = frozenset()
    ignored: frozenset[str] = frozenset()
    inserts: bool = True

    @property
    def filters_columns(self) -> bool:
        return bool(self.columns or self.ignored)

    def counts(self, names: Iterable[str]) -> bool:
        names = set(names)
        if self.columns:
            return bool(names & self.columns)
        return bool(names - self.ignored)


# table name -> (revision key, updated_by, watch) for every revision watching it
_watched: dict[str, list[tuple[str, str, Watch]]] = {}
_keys: set[str] = set()


def watch(key: str, updated_by: str, tables: Mapping[str, Watch]) -> None:
    """Move revision ``key`` on every session write (flush or statement) to
    ``tables`` that its watch counts."""
    for table, rule in tables.items():
        _watched.setdefault(table, []).append((key, updated_by, rule))
    _keys.add(key)


def table_name(obj) -> Optional[str]:
    """The table an ORM instance is stored in (None for anything else)."""
    return getattr(getattr(obj, "__table__", None), "name", None)


def mark(session: Session, key: str, updated_by: str) -> None:
    """Move revision ``key`` when ``session``'s transaction commits."""
    session.connection()  # begin it, so that rolling it back drops the mark
    session.info.setdefault(_PENDING, {})[key] = updated_by


def marked(session: Session, key: str) -> bool:
    return key in session.info.get(_PENDING, ())


def _changed_names(obj) -> set[str]:
    """Column names and attribute keys of ``obj``'s modified column attributes."""
    state = inspect(obj)
    names: set[str] = set()
    for prop in state.mapper.column_attrs:
        if state.attrs[prop.key].history.has_changes():
            names.add(prop.key)
            names.update(column.name for column in prop.columns)
    return names


def _flush_marks(session: Session) -> Iterator[tuple[str, str]]:
    for obj in session.new:
        for key, updated_by, rule in _watched.get(table_name(obj), ()):
            if rule.inserts:
                yield key, updated_by
    for obj in session.deleted:
        for key, updated_by, _ in _watched.get(table_name(obj), ()):
            yield key, updated_by
    for obj in session.dirty:
        entries = _watched.get(table_name(obj))
        if not entries or not session.is_modified(obj):
            continue
        names = None
        for key, updated_by, rule in entries:
            if rule.filters_columns:
                names = _changed_names(obj) if names is None else names
                if not rule.counts(names):
                    continue
            yield key, updated_by


def _statement_columns(statement) -> Optional[set[str]]:
    """Names an UPDATE assigns, or None when they cannot be determined.

    Reads SQLAlchemy's private value attributes; anything unexpected there
    yields None, which callers count as touching every column.
    """
    names: set[str] = set()
    try:
        values = getattr(statement, "_values", None) or {}
        ordered = getattr(statement, "_ordered_values", None) or ()
        multi = getattr(statement, "_multi_values", None) or ()
        keys = [*values.keys(), *(key for key, _ in ordered)]
        for rows in multi:
            for row in rows:
                keys.extend(row.keys() if isinstance(row, dict) else ())
    except (AttributeError, TypeError, ValueError):
        return None
    for key in keys:
        name = getattr(key, "key", None) or getattr(key, "name", None) or (key if isinstance(key, str) else None)
        if name is None:
            return None
        names.add(str(name))
        column_name = getattr(key, "name", None)
        if column_name:
            names.add(str(column_name))
    return names or None


@event.listens_for(Session, "before_flush")
def _mark_flush(session, _flush_context, _instances) -> None:
    pending = session.info.get(_PENDING, {})
    if _keys.issubset(pending):
        return
    for key, updated_by in _flush_marks(session):
        if not marked(session, key):
            mark(session, key, updated_by)


@event.listens_for(Session, "do_orm_execute")
def _mark_statement(state) -> None:
    if not (state.is_update or state.is_delete or state.is_insert):
        return
    mapper = state.bind_mapper
    table = mapper.local_table if mapper is not None else getattr(state.statement, "table", None)
    entries = _watched.get(getattr(table, "name", None))
    if not entries:
        return
    names = None
    if state.is_update and any(rule.filters_columns for _, _, rule in entries):
        names = _statement_columns(state.statement)
    for key, updated_by, rule in entries:
        if marked(state.session, key):
            continue
        if state.is_insert:
            touched = rule.inserts
        elif state.is_delete or not rule.filters_columns:
            touched = True
        else:
            touched = names is None or rule.counts(names)
        if touched:
            mark(state.session, key, updated_by)


def after_commit(key: str, callback: Callable[[], None]) -> None:
    """Run ``callback`` in this process after each commit that moved ``key``."""
    _on_commit.setdefault(key, []).append(callback)


@event.listens_for(Session, "before_commit")
def _write(session: Session) -> None:
    if session.in_nested_transaction():
        return  # a savepoint release: the outer commit writes
    session.flush()  # what commit would flush next may mark more revisions
    pending = session.info.pop(_PENDING, None)
    if not pending:
        return
    connection = session.connection()
    for key in sorted(pending):
        config_revision.bump_revision(connection, key, pending[key])
    session.info[_WRITTEN] = tuple(sorted(pending))


@event.listens_for(Session, "after_commit")
def _committed(session: Session) -> None:
    for key in session.info.pop(_WRITTEN, ()):
        for callback in _on_commit.get(key, ()):
            callback()


@event.listens_for(Session, "after_transaction_end")
def _reset(session: Session, transaction) -> None:
    if transaction.parent is None:
        session.info.pop(_PENDING, None)
        session.info.pop(_WRITTEN, None)
