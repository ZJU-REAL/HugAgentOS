"""Remove the retired Batch feature from existing databases (Alembic and SQLite startup).

Stop old application workers and back up the database first: deleted execution data
can only be restored from a backup. Ordinary conversations, files, plans, automations
and workflow jobs remain intact.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from core.db._sqlite_ddl import autoload_table_getter
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Connection

_FLAGS = {"batch_chat", "batch_mode_active", "disable_batch_plan",
          "batchChat", "batchModeActive", "batch_runner", "batch_plan"}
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


_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _chunks(values):
    for start in range(0, len(values), _BATCH_ROWS):
        yield values[start:start + _BATCH_ROWS]


def _clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items() if key not in _FLAGS}
    if isinstance(value, list):
        return [
            _clean(item) for item in value
            if item not in ("batch_runner", "batch_plan")
            and not (isinstance(item, dict)
                     and (item.get("id", item.get("server_id")) == "batch_runner"
                          or item.get("tool_name", item.get("name")) == "batch_plan"))
        ]
    return value


def retire_batch_execution(bind: Connection) -> dict[str, int]:
    """Retire only Batch-owned records, in the caller's transaction."""
    names, table = autoload_table_getter(bind)
    report: dict[str, int] = {}

    def delete_where(name: str, column: str, values: tuple[str, ...]):
        target = table(name)
        if target is not None and column in target.c:
            report[name] = report.get(name, 0) + sum(
                bind.execute(target.delete().where(target.c[column].in_(chunk))).rowcount
                for chunk in _chunks(values)
            )

    # Remove child execution state explicitly as well as via FK cascades.
    runs = table("chat_runs")
    batch_runs: list[str] = []
    if runs is not None:
        batch_runs = list(bind.execute(sa.select(runs.c.run_id).where(
            sa.type_coerce(runs.c.request_payload, _JSON)["kind"].as_string() == "batch_item"
        )).scalars())
    if batch_runs:
        ledger = table("tool_effect_ledger")
        effect_ids = []
        if ledger is not None:
            for chunk in _chunks(batch_runs):
                effect_ids.extend(bind.execute(sa.select(ledger.c.effect_id).where(
                    ledger.c.run_id.in_(chunk)
                )).scalars())
        if effect_ids:
            delete_where("tool_call_logs", "effect_id", tuple(effect_ids))
            delete_where("tool_effect_receipts", "effect_id", tuple(effect_ids))
        for name in ("tool_effect_leases", "tool_effect_ledger",
                     "chat_run_operations", "chat_steer_queue",
                     "harness_usage_cursors", "harness_usage_attempts",
                     "harness_event_cursors", "harness_event_log"):
            delete_where(name, "run_id", tuple(batch_runs))
        delete_where("chat_runs", "run_id", tuple(batch_runs))

    delete_where("tool_call_logs", "mcp_server", ("batch_runner",))
    delete_where("tool_call_logs", "tool_name", ("batch_plan",))
    delete_where("tool_effect_leases", "effect_id", tuple(bind.execute(
        sa.select(table("tool_effect_ledger").c.effect_id).where(
            table("tool_effect_ledger").c.tool_name == "batch_plan"
        )
    ).scalars()) if "tool_effect_ledger" in names else ())
    delete_where("tool_effect_ledger", "tool_name", ("batch_plan",))
    delete_where("tool_effect_receipts", "tool_name", ("batch_plan",))
    delete_where("catalog_overrides", "item_id", ("batch_runner",))
    delete_where("admin_mcp_servers", "server_id", ("batch_runner",))

    for name, columns in _CONFIG_COLUMNS.items():
        target = table(name)
        if target is None:
            continue
        (key,) = target.primary_key.columns
        for column in columns:
            if column not in target.c:
                continue
            # Every retired name contains "batch", so the database picks the few rows worth
            # loading; these columns hold whole conversations.
            found = list(bind.execute(sa.select(key).where(
                sa.cast(target.c[column], sa.Text).like("%batch%")
            )).scalars())
            for chunk in _chunks(found):
                rows = bind.execute(sa.select(key, target.c[column]).where(key.in_(chunk))).all()
                for ident, original in rows:
                    if not isinstance(original, (dict, list)):
                        continue
                    cleaned = _clean(original)
                    if cleaned != original:
                        bind.execute(target.update().where(key == ident).values({column: cleaned}))
                        report[name + "." + column] = report.get(name + "." + column, 0) + 1

    blocks = table("content_blocks")
    if blocks is not None:
        for row in bind.execute(sa.select(blocks.c.id, blocks.c.payload).where(
            blocks.c.id.in_(_CONTENT_IDS)
        )):
            cleaned = _clean(row.payload)
            if cleaned != row.payload:
                bind.execute(blocks.update().where(blocks.c.id == row.id)
                             .values(payload=cleaned))
                report["content_blocks"] = report.get("content_blocks", 0) + 1

    if "batch_plans" in names:
        target = table("batch_plans")
        report["batch_plans"] = bind.execute(sa.select(sa.func.count()).select_from(target)).scalar_one()
        target.drop(bind)
    return report
