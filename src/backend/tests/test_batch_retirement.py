"""Data retirement must delete Batch state without deleting shared features."""

import sqlalchemy as sa

from core.foundation.db.upgrades.batch_retirement import retire_batch_execution

# table: (primary key, payload column, rows before, rows after); None payloads are plain id tables.
TABLES = {
    "admin_mcp_servers": (
        "server_id",
        None,
        {"batch_runner": None, "web_fetch": None},
        {"web_fetch": None},
    ),
    "chat_sessions": (
        "chat_id",
        "metadata",
        {
            "c": {
                "batch_chat": True,
                "batch_mode_active": True,
                "workflow_chat": True,
                "title_manually_set": True,
            }
        },
        {"c": {"workflow_chat": True, "title_manually_set": True}},
    ),
    "chat_messages": (
        "message_id",
        "tool_calls",
        {
            "m": [
                {"tool_name": "batch_plan", "result": {"plan_id": "retired"}},
                {"tool_name": "web_fetch", "result": {"text": "keep"}},
            ]
        },
        {"m": [{"tool_name": "web_fetch", "result": {"text": "keep"}}]},
    ),
    "roles": (
        "role_id",
        "permissions",
        {"user": {"allowed_apps": ["plan_mode", "batch_runner"]}},
        {"user": {"allowed_apps": ["plan_mode"]}},
    ),
    "scheduled_tasks": (
        "task_id",
        "enabled_mcp_ids",
        {"daily": ["batch_runner", "web_fetch"]},
        {"daily": ["web_fetch"]},
    ),
    "content_blocks": (
        "id",
        "payload",
        {"app_config": {"apps": [{"id": "batch_runner"}, {"id": "custom"}]}},
        {"app_config": {"apps": [{"id": "custom"}]}},
    ),
    "chat_runs": (
        "run_id",
        "request_payload",
        {"batch": {"kind": "batch_item"}, "ordinary": {"kind": "stream", "message": "keep"}},
        {"ordinary": {"kind": "stream", "message": "keep"}},
    ),
    "catalog_overrides": (
        "item_id",
        None,
        {"batch_runner": None, "web_fetch": None},
        {"web_fetch": None},
    ),
    "batch_plans": ("plan_id", None, {"retired": None}, None),
}


def test_deletes_retired_data_preserves_shared_records_and_is_idempotent():
    engine = sa.create_engine("sqlite:///:memory:")
    metadata = sa.MetaData()
    tables = {
        name: sa.Table(
            name,
            metadata,
            sa.Column(key, sa.String, primary_key=True),
            *([sa.Column(payload, sa.JSON)] if payload else []),
        )
        for name, (key, payload, _, _) in TABLES.items()
    }
    with engine.begin() as bind:
        assert retire_batch_execution(bind) == {}
        metadata.create_all(bind)
        for name, (key, payload, before, _) in TABLES.items():
            rows = [{key: k, **({payload: v} if payload else {})} for k, v in before.items()]
            bind.execute(tables[name].insert(), rows)

        assert retire_batch_execution(bind)["batch_plans"] == 1

        assert not sa.inspect(bind).has_table("batch_plans")
        for name, (_, payload, _, after) in TABLES.items():
            if after is not None:
                rows = bind.execute(sa.select(tables[name])).all()
                assert {row[0]: row[1] if payload else None for row in rows} == after, name
        assert not any(retire_batch_execution(bind).values())
    engine.dispose()
