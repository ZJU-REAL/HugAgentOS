"""Remove the retired Batch feature from existing databases (Alembic and SQLite startup).

Stop old application workers and back up the database first: deleted execution data
can only be restored from a backup. Ordinary conversations, files, plans, automations
and workflow jobs remain intact.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from core.foundation.db.models.column_types import JSONType
from core.foundation.db.upgrades._sqlite_ddl import autoload_table_getter
from sqlalchemy.engine import Connection

_FLAGS = {
    "batch_chat",
    "batch_mode_active",
    "disable_batch_plan",
    "batchChat",
    "batchModeActive",
    "batch_runner",
    "batch_plan",
}
_CONFIG_COLUMNS = {
    "users_shadow": ("metadata",),
    "teams": ("default_permissions",),
    "roles": ("permissions",),
    "chat_sessions": ("metadata",),
    "chat_messages": ("tool_calls",),
    "admin_skills": ("allowed_tools",),
    "chat_runs": ("request_payload", "recovery_snapshot"),
    "user_agents": ("mcp_server_ids", "extra_config"),
    "scheduled_tasks": ("enabled_mcp_ids",),
    "plans": ("metadata",),
    "plan_steps": ("expected_tools",),
    "projects": ("metadata",),
}
# Rows read and rewritten, and values bound, per statement.
_BATCH_ROWS = 200
_CONTENT_IDS = {"app_config", "page_config", "docs_capabilities"}


def _chunks(values):
    for start in range(0, len(values), _BATCH_ROWS):
        yield values[start : start + _BATCH_ROWS]


def _clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items() if key not in _FLAGS}
    if isinstance(value, list):
        return [
            _clean(item)
            for item in value
            if item not in ("batch_runner", "batch_plan")
            and not (
                isinstance(item, dict)
                and (
                    item.get("id", item.get("server_id")) == "batch_runner"
                    or item.get("tool_name", item.get("name")) == "batch_plan"
                )
            )
        ]
    return value


# What a run leaves behind, removed explicitly as well as via FK cascades.
_RUN_TABLES = (
    "tool_effect_leases",
    "tool_effect_ledger",
    "chat_run_operations",
    "chat_steer_queue",
    "harness_usage_cursors",
    "harness_usage_attempts",
    "harness_event_cursors",
    "harness_event_log",
)


class _Retirement:
    """One pass over an existing database; tables or columns it lacks are skipped."""

    def __init__(self, bind: Connection):
        self.bind = bind
        _names, self.table = autoload_table_getter(bind)
        self.report: dict[str, int] = {}

    def _count(self, key: str, rows: int) -> None:
        self.report[key] = self.report.get(key, 0) + rows

    def delete_where(self, name: str, column: str, values: tuple[str, ...]) -> None:
        target = self.table(name)
        if target is not None and column in target.c:
            deleted = sum(
                self.bind.execute(target.delete().where(target.c[column].in_(chunk))).rowcount
                for chunk in _chunks(values)
            )
            self._count(name, deleted)

    def _effect_ids(self, *conditions) -> tuple[str, ...]:
        """Effects of the ledger rows that match any of the conditions, one query each."""
        ledger = self.table("tool_effect_ledger")
        return tuple(
            effect_id
            for condition in conditions
            for effect_id in self.bind.execute(
                sa.select(ledger.c.effect_id).where(condition)
            ).scalars()
        )

    def delete_runs(self) -> None:
        """Runs that executed one item of a batch, with their execution state."""
        runs = self.table("chat_runs")
        if runs is None:
            return
        kind = sa.type_coerce(runs.c.request_payload, JSONType)["kind"].as_string()
        batch_runs = tuple(
            self.bind.execute(sa.select(runs.c.run_id).where(kind == "batch_item")).scalars()
        )
        if not batch_runs:
            return
        ledger = self.table("tool_effect_ledger")
        if ledger is not None:
            effects = self._effect_ids(
                *(ledger.c.run_id.in_(chunk) for chunk in _chunks(batch_runs))
            )
            if effects:
                self.delete_where("tool_call_logs", "effect_id", effects)
                self.delete_where("tool_effect_receipts", "effect_id", effects)
        for name in (*_RUN_TABLES, "chat_runs"):
            self.delete_where(name, "run_id", batch_runs)

    def delete_tool_records(self) -> None:
        self.delete_where("tool_call_logs", "mcp_server", ("batch_runner",))
        self.delete_where("tool_call_logs", "tool_name", ("batch_plan",))
        ledger = self.table("tool_effect_ledger")
        effects = () if ledger is None else self._effect_ids(ledger.c.tool_name == "batch_plan")
        self.delete_where("tool_effect_leases", "effect_id", effects)
        self.delete_where("tool_effect_ledger", "tool_name", ("batch_plan",))
        self.delete_where("tool_effect_receipts", "tool_name", ("batch_plan",))
        self.delete_where("catalog_overrides", "item_id", ("batch_runner",))
        self.delete_where("admin_mcp_servers", "server_id", ("batch_runner",))

    def clean_settings(self) -> None:
        for name, columns in _CONFIG_COLUMNS.items():
            target = self.table(name)
            if target is not None:
                for column in columns:
                    if column in target.c:
                        self._clean_column(target, target.c[column])

    def _clean_column(self, target: sa.Table, column: sa.Column) -> None:
        (key,) = target.primary_key.columns
        # Every retired name contains "batch", so the database picks the few rows worth
        # loading; these columns hold whole conversations.
        mentions_batch = sa.cast(column, sa.Text).like("%batch%")
        found = list(self.bind.execute(sa.select(key).where(mentions_batch)).scalars())
        for chunk in _chunks(found):
            rows = self.bind.execute(sa.select(key, column).where(key.in_(chunk))).all()
            for ident, original in rows:
                if not isinstance(original, (dict, list)):
                    continue
                cleaned = _clean(original)
                if cleaned != original:
                    self.bind.execute(
                        target.update().where(key == ident).values({column.name: cleaned})
                    )
                    self._count(f"{target.name}.{column.name}", 1)

    def clean_content_blocks(self) -> None:
        blocks = self.table("content_blocks")
        if blocks is None:
            return
        for row in self.bind.execute(
            sa.select(blocks.c.id, blocks.c.payload).where(blocks.c.id.in_(_CONTENT_IDS))
        ):
            cleaned = _clean(row.payload)
            if cleaned != row.payload:
                self.bind.execute(
                    blocks.update().where(blocks.c.id == row.id).values(payload=cleaned)
                )
                self._count("content_blocks", 1)

    def drop_plans(self) -> None:
        plans = self.table("batch_plans")
        if plans is not None:
            self.report["batch_plans"] = self.bind.execute(
                sa.select(sa.func.count()).select_from(plans)
            ).scalar_one()
            plans.drop(self.bind)


def retire_batch_execution(bind: Connection) -> dict[str, int]:
    """Retire only Batch-owned records, in the caller's transaction."""
    retirement = _Retirement(bind)
    retirement.delete_runs()
    retirement.delete_tool_records()
    retirement.clean_settings()
    retirement.clean_content_blocks()
    retirement.drop_plans()
    return retirement.report
