"""The community migration chain on PostgreSQL, from empty and from early releases with data."""

import pytest
from sqlalchemy import create_engine, text
from tests.postgres_support import fresh_database
from tests.schema_compare import alembic, differences

# Known and harmless; anything else means a change reached only one side.
ACCEPTED = {
    "migrations only: table alembic_version",
}
_SEED = (
    "INSERT INTO users_shadow (user_id, username, user_center_id, metadata) VALUES ('u', 'n', 'u', '{}')",
    "INSERT INTO chat_sessions (chat_id, user_id, title) VALUES ('c', 'u', 't'), ('empty', 'u', 't')",
    "INSERT INTO chat_messages (message_id, chat_id, role, content, created_at, tool_calls) VALUES "
    "('late', 'c', 'assistant', 'b', '2026-08-02', 'null'), ('early', 'c', 'user', 'a', '2026-08-01', NULL)",
    "INSERT INTO chat_runs (run_id, chat_id, user_id, message_id, status, run_phase, operation_seq, "
    "snapshot_version, last_event_offset, last_operation_safety, created_at, updated_at) VALUES "
    "('r2', 'c', 'u', 'late', 'completed', 'done', 0, 0, 0, 'replayable', '2026-08-02 04:00Z', now()), "
    "('r1', 'c', 'u', 'x', 'completed', 'done', 0, 0, 0, 'replayable', '2026-08-02 03:00Z', now())",
    "INSERT INTO subagent_call_logs (id, message_id, subagent_name, status, created_at) "
    "VALUES ('log', 'late', 's', 'success', now())",
)
# What a database of that revision did not have yet, taken away from a current one.
_BEFORE_TASK_NUMBERS = (
    "DROP TABLE task_number_counters",
    "ALTER TABLE chat_runs DROP COLUMN task_no, DROP COLUMN subtask_seq",
    "ALTER TABLE subagent_call_logs DROP COLUMN task_no, DROP COLUMN child_seq",
    "ALTER TABLE chat_sessions DROP COLUMN parent_chat_id",
    "ALTER TABLE chat_messages DROP COLUMN usage_is_history, DROP COLUMN usage_provider_id, "
    "DROP COLUMN recorded_run_id, DROP COLUMN tool_calls_display",
    "DROP TABLE channel_inbound_receipts",
)
_BEFORE_SEQUENCES = (
    *_BEFORE_TASK_NUMBERS,
    "ALTER TABLE chat_messages DROP COLUMN chat_seq, DROP COLUMN model_steps",
    "ALTER TABLE chat_sessions DROP COLUMN next_message_seq",
    "ALTER TABLE chat_runs DROP COLUMN writer_slot, DROP CONSTRAINT chat_runs_status_check",
    "ALTER TABLE chat_runs ADD CONSTRAINT chat_runs_status_check "
    "CHECK (status IN ('pending', 'running', 'completed', 'failed', 'cancelled'))",
)


@pytest.fixture
def url():
    with fresh_database() as url:
        yield url


def _run(url, *statements):
    engine = create_engine(url)
    with engine.begin() as connection:
        results = [connection.execute(text(statement)) for statement in statements]
        rows = results[-1].all() if results[-1].returns_rows else None
    engine.dispose()
    return rows


def _assert_matches_models(url):
    from core.foundation.db.edition import ce_create_all

    with fresh_database() as models_url:
        migrated, modelled = create_engine(url), create_engine(models_url)
        ce_create_all(modelled)
        found = differences(migrated, modelled)
        migrated.dispose()
        modelled.dispose()
    assert not found - ACCEPTED, "\n".join(sorted(found - ACCEPTED))


def test_the_chain_builds_what_the_models_describe_and_can_go_back(url):
    alembic(url, "upgrade", "head")
    _assert_matches_models(url)
    alembic(url, "downgrade", "ce_0049")  # the foreign key of a model-built database has another name
    alembic(url, "upgrade", "head")
    _assert_matches_models(url)


@pytest.mark.parametrize("revision, missing", [
    ("ce_0019", _BEFORE_TASK_NUMBERS), ("ce_0006", _BEFORE_SEQUENCES),
])
def test_an_early_database_upgrades_with_its_data(url, revision, missing):
    """It stopped at the first reconciling revision: ``chat_runs.task_no`` has no default."""
    from core.foundation.db.edition import ce_create_all

    engine = create_engine(url)
    ce_create_all(engine)
    engine.dispose()
    alembic(url, "stamp", revision)
    _run(url, *missing)
    sequenced = "chat_messages (message_id, chat_seq," if revision == "ce_0019" else "chat_messages (message_id,"
    seed = [statement.replace("chat_messages (message_id,", sequenced) for statement in _SEED]
    if revision == "ce_0019":
        seed[2] = seed[2].replace("('late',", "('late', 2,").replace("('early',", "('early', 1,")
    _run(url, *seed)

    alembic(url, "upgrade", "head")

    _assert_matches_models(url)
    assert _run(url, "SELECT message_id, chat_seq, tool_calls IS NULL FROM chat_messages ORDER BY chat_seq") == [
        ("early", 1, True), ("late", 2, True)]
    numbers = dict(_run(url, "SELECT run_id, task_no FROM chat_runs"))
    assert numbers["r1"].endswith("-20260802-0001") and numbers["r2"].endswith("-20260802-0002")
    assert _run(url, "SELECT task_no FROM subagent_call_logs") == [(numbers["r2"] + "-01",)]
    assert _run(url, "SELECT last_seq FROM task_number_counters") == [(2,)]


def test_a_unique_rule_existing_rows_break_does_not_stop_the_upgrade(url):
    alembic(url, "upgrade", "ce_0060")
    # The baseline builds today's models, so take the rule away to stand for an older database.
    _run(
        url,
        "DROP INDEX ux_projects_personal_name",
        "INSERT INTO users_shadow (user_id, username) VALUES ('u', 'n')",
        "INSERT INTO projects (project_id, name, kind, owner_user_id, pinned) VALUES "
        "('a', 'same', 'personal', 'u', false), ('b', 'same', 'personal', 'u', false)",
    )
    assert "ux_projects_personal_name skipped" in alembic(url, "upgrade", "ce_fixschema01")
    assert _run(url, "SELECT count(*) FROM projects") == [(2,)]
    _run(url, "UPDATE projects SET name = 'other' WHERE project_id = 'b'")
    alembic(url, "stamp", "ce_0060")
    alembic(url, "upgrade", "ce_fixschema01")
    assert _run(url, "SELECT indisunique FROM pg_index WHERE indexrelid = 'ux_projects_personal_name'::regclass") == [
        (True,)]


def test_content_versions_are_read_without_the_content(tmp_path):
    from datetime import datetime, timezone

    from api.routes.v1.content import get_docs_versions
    from core.foundation.db.models import ContentBlock
    from core.workspace.site_content.constants import DOCS_BLOCK_MAP
    from tests.db_support import file_engine, session_factory

    engine = file_engine(tmp_path / "content.db")
    alias, block_id = next(iter(DOCS_BLOCK_MAP.items()))
    with session_factory(engine)() as db:
        db.add(ContentBlock(id=block_id, payload=[], updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc)))
        db.commit()
        versions = get_docs_versions(db)["data"]
    assert versions.pop(alias).startswith("2026-01-01") and set(versions.values()) == {None}
    engine.dispose()
