"""Schema and backfill for task numbers, shared by EE/CE Alembic and desktop SQLite."""

from __future__ import annotations

import re
from datetime import datetime, timezone

import sqlalchemy as sa
from core.foundation.db.models.chat_runs import subtask_number, task_number
from core.foundation.db.upgrades._sqlite_ddl import (
    column_names,
    index_and_unique_names,
    is_nullable,
)
from core.foundation.db.utc_datetime import UTCDateTime
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

_RUN_AGENT_TYPES = {"plan_mode", "user_agent_direct"}
_BATCH = 1000
_TASK_NO = re.compile(r"^RW-(\d{8})-(\d+)$")

_runs = sa.table(
    "chat_runs",
    sa.column("run_id", sa.String),
    sa.column("message_id", sa.String),
    sa.column("created_at", UTCDateTime(timezone=True)),
    sa.column("task_no", sa.String),
    sa.column("subtask_seq", sa.Integer),
)
_logs = sa.table(
    "subagent_call_logs",
    sa.column("id", sa.String),
    sa.column("message_id", sa.String),
    sa.column("subagent_type", sa.String),
    sa.column("parent_subagent_log_id", sa.String),
    sa.column("created_at", UTCDateTime(timezone=True)),
    sa.column("task_no", sa.String),
    sa.column("child_seq", sa.Integer),
)
_counters = sa.table(
    "task_number_counters", sa.column("day", sa.String), sa.column("last_seq", sa.Integer)
)


def _local_day(at) -> str:
    if at is None:
        at = datetime.now(timezone.utc)
    elif at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return f"{at.astimezone():%Y%m%d}"


def _update(bind, table, key, rows: dict, columns: tuple[str, ...]) -> None:
    if not rows:
        return
    statement = (
        table.update()
        .where(table.c[key] == sa.bindparam("_key"))
        .values(**{name: sa.bindparam(f"_{name}") for name in columns})
    )
    batch = [{"_key": rk, **{f"_{n}": vals[n] for n in columns}} for rk, vals in rows.items()]
    for start in range(0, len(batch), _BATCH):
        bind.execute(statement, batch[start : start + _BATCH])


def _save_counters(bind, last_seq: dict[str, int]) -> None:
    if not last_seq:
        return
    insert = postgresql_insert if bind.dialect.name == "postgresql" else sqlite_insert
    stmt = insert(_counters).values(day=sa.bindparam("day"), last_seq=sa.bindparam("last_seq"))
    stmt = stmt.on_conflict_do_update(
        index_elements=[_counters.c.day], set_={"last_seq": stmt.excluded.last_seq}
    )
    bind.execute(stmt, [{"day": day, "last_seq": seq} for day, seq in last_seq.items()])


def _stream(bind, statement):
    """Rows in batches from a cursor the server keeps: these tables hold years of history."""
    result = bind.execute(statement, execution_options={"yield_per": _BATCH})
    return result.partitions()


def _known_counters(bind) -> dict[str, int]:
    """The last number of each day: what the counters say, or a number already handed out."""
    counters = dict(bind.execute(sa.select(_counters.c.day, _counters.c.last_seq)).all())
    for batch in _stream(bind, sa.select(_runs.c.task_no).where(_runs.c.task_no.isnot(None))):
        for (task_no,) in batch:
            if match := _TASK_NO.match(task_no):
                counters[match[1]] = max(counters.get(match[1], 0), int(match[2]))
    return counters


def _number_runs(bind) -> int:
    counters, changed_days, numbered = _known_counters(bind), {}, 0
    unnumbered = (
        sa.select(_runs.c.run_id, _runs.c.created_at)
        .where(sa.func.coalesce(_runs.c.task_no, "") == "")
        .order_by(_runs.c.created_at, _runs.c.run_id)
    )
    for batch in _stream(bind, unnumbered):
        updates = {}
        for run_id, created_at in batch:
            day = _local_day(created_at)
            counters[day] = changed_days[day] = counters.get(day, 0) + 1
            updates[run_id] = {"task_no": task_number(day, counters[day])}
        _update(bind, _runs, "run_id", updates, ("task_no",))
        numbered += len(updates)
    _save_counters(bind, changed_days)
    return numbered


def _number_calls_of_message(rows) -> tuple[dict[str, dict], dict[str, dict]]:
    """Number one message's sub-agent calls; ``rows`` are its calls, oldest first."""
    # An answer that several runs wrote belongs to the latest of them.
    run = max(
        rows, key=lambda row: (row.run_created_at is not None, row.run_created_at, row.run_id)
    )
    rows = [row for row in rows if row.run_id == run.run_id]
    run_seq, run_updates, log_updates = run.subtask_seq or 0, {}, {}
    log_no = {row.id: row.task_no for row in rows if row.task_no}
    log_seq = {row.id: row.child_seq or 0 for row in rows}
    for row in rows:
        if row.task_no:
            continue
        parent = row.parent_subagent_log_id
        if row.subagent_type in _RUN_AGENT_TYPES:
            log_no[row.id] = run.run_task_no
        elif parent in log_no:
            log_seq[parent] += 1
            log_no[row.id] = subtask_number(log_no[parent], log_seq[parent])
            log_updates.setdefault(parent, {})["child_seq"] = log_seq[parent]
        else:
            run_seq += 1
            log_no[row.id] = subtask_number(run.run_task_no, run_seq)
            run_updates[run.run_id] = {"subtask_seq": run_seq}
        log_updates.setdefault(row.id, {})["task_no"] = log_no[row.id]
    return run_updates, log_updates


def _number_subagent_calls(bind) -> int:
    calls = (
        sa.select(
            _logs.c.id,
            _logs.c.message_id,
            _logs.c.subagent_type,
            _logs.c.parent_subagent_log_id,
            _logs.c.task_no,
            _logs.c.child_seq,
            _runs.c.run_id,
            _runs.c.subtask_seq,
            _runs.c.task_no.label("run_task_no"),
            _runs.c.created_at.label("run_created_at"),
        )
        .join(_runs, _runs.c.message_id == _logs.c.message_id)
        .order_by(_logs.c.message_id, _logs.c.created_at, _logs.c.id)
    )
    numbered = 0
    group: list = []
    run_updates: dict[str, dict] = {}
    log_updates: dict[str, dict] = {}

    def finish_message() -> None:
        runs, logs = _number_calls_of_message(group)
        run_updates.update(runs)
        log_updates.update(logs)
        group.clear()

    def write() -> int:
        _update_mixed(bind, _runs, "run_id", run_updates)
        _update_mixed(bind, _logs, "id", log_updates)
        count = sum("task_no" in values for values in log_updates.values())
        run_updates.clear()
        log_updates.clear()
        return count

    for batch in _stream(bind, calls):
        for row in batch:
            if group and group[0].message_id != row.message_id:
                finish_message()
            group.append(row)
        numbered += write()
    if group:
        finish_message()
    return numbered + write()


def _update_mixed(bind, table, key, updates: dict[str, dict]) -> None:
    """One UPDATE per set of changed columns."""
    groups: dict[tuple[str, ...], dict] = {}
    for row_key, values in updates.items():
        groups.setdefault(tuple(sorted(values)), {})[row_key] = values
    for columns, rows in groups.items():
        _update(bind, table, key, rows, columns)


def backfill_task_numbers(bind) -> dict[str, int]:
    """Number every run and sub-agent call that has no task number yet; return how many."""
    runs = _number_runs(bind)
    has_logs = sa.inspect(bind).has_table("subagent_call_logs")
    return {"runs": runs, "subagent_calls": _number_subagent_calls(bind) if has_logs else 0}


def upgrade_task_numbers(op) -> None:
    """Add, fill and protect the task numbers.

    Every step looks at what is there: a community database may already have some of it from an
    earlier revision that reconciles with the current models.
    """
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("task_number_counters"):
        op.create_table(
            "task_number_counters",
            sa.Column("day", sa.String(8), primary_key=True),
            sa.Column("last_seq", sa.Integer(), nullable=False),
        )
    for table, number_length, counter in (
        ("chat_runs", 32, "subtask_seq"),
        ("subagent_call_logs", 64, "child_seq"),
    ):
        present = column_names(bind, table)
        with op.batch_alter_table(table) as batch:
            if "task_no" not in present:
                batch.add_column(sa.Column("task_no", sa.String(number_length), nullable=True))
            if counter not in present:
                batch.add_column(
                    sa.Column(counter, sa.Integer(), nullable=False, server_default="0")
                )
    backfill_task_numbers(bind)
    unique = "uq_chat_runs_task_no" not in index_and_unique_names(bind, "chat_runs")
    nullable = is_nullable(bind, "chat_runs", "task_no")
    if unique or nullable:
        with op.batch_alter_table("chat_runs") as batch:
            if nullable:
                batch.alter_column("task_no", existing_type=sa.String(32), nullable=False)
            if unique:
                batch.create_unique_constraint("uq_chat_runs_task_no", ["task_no"])
    op.create_index(
        "ix_subagent_call_logs_task_no", "subagent_call_logs", ["task_no"], if_not_exists=True
    )


def downgrade_task_numbers(op) -> None:
    op.drop_index("ix_subagent_call_logs_task_no", table_name="subagent_call_logs")
    with op.batch_alter_table("subagent_call_logs") as batch:
        batch.drop_column("child_seq")
        batch.drop_column("task_no")
    with op.batch_alter_table("chat_runs") as batch:
        batch.drop_constraint("uq_chat_runs_task_no", type_="unique")
        batch.drop_column("subtask_seq")
        batch.drop_column("task_no")
    op.drop_table("task_number_counters")
