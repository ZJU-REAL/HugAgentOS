"""Recovery snapshots are written in place: same stored value, without reading the old one."""

import os
from uuid import uuid4

import pytest
from core.foundation.db.engine import Base
from core.foundation.db.models import ChatRun, ChatSession, UserShadow
from core.runs.journal.run_journal import RunJournal
from core.runs.journal.snapshot_json import merged_snapshot, snapshot_value, snapshot_with_context
from sqlalchemy import create_engine, event, text
from tests.db_support import file_engine, session_factory

_POSTGRES_URL = os.getenv("RUN_JOURNAL_POSTGRES_URL", "").strip()


@pytest.fixture(params=["sqlite", "postgresql"])
def runs(request, tmp_path):
    if request.param == "sqlite":
        engine, schema = file_engine(tmp_path / "snapshots.db"), None
    else:
        if not _POSTGRES_URL:
            pytest.skip("set RUN_JOURNAL_POSTGRES_URL to run PostgreSQL integration")
        schema = f"snap_{uuid4().hex[:8]}"
        engine = create_engine(_POSTGRES_URL, connect_args={"options": f"-csearch_path={schema}"})
        with engine.begin() as connection:
            connection.execute(text(f"CREATE SCHEMA {schema}"))
        tables = [m.__table__ for m in (UserShadow, ChatSession, ChatRun)]
        Base.metadata.create_all(
            engine, tables=[t for t in Base.metadata.sorted_tables if t.name in _needed(tables)]
        )
    sessions = session_factory(engine)
    with sessions() as db:
        db.add(UserShadow(user_id="u", user_center_id="u", username="u"))
        db.flush()
        db.add(ChatSession(chat_id="c", user_id="u", title="t"))
        db.commit()
    yield sessions
    if schema:
        with engine.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
    engine.dispose()


def _needed(tables):
    """The tables and everything their foreign keys reach, plus the insert counters."""
    names, queue = {"task_number_counters", "chat_run_operations"}, list(tables)
    queue += [Base.metadata.tables[name] for name in tuple(names)]
    while queue:
        table = queue.pop()
        names.add(table.name)
        queue += [fk.column.table for fk in table.foreign_keys if fk.column.table.name not in names]
    return names


def _write(sessions, stored, build):
    with sessions() as db:
        db.add(
            ChatRun(run_id="r", chat_id="c", user_id="u", message_id="m", recovery_snapshot=stored)
        )
        db.commit()
        db.get(ChatRun, "r").recovery_snapshot = build(db)
        db.commit()
    with sessions() as db:
        return db.get(ChatRun, "r").recovery_snapshot


_VALUES = {
    "文本": '引号" 反斜杠\\ 换行\n',
    "n": None,
    "list": [1, 2.5, True],
    "o": {"k": "v"},
    "$.x": 1,
}


def test_a_snapshot_is_stored_as_the_value_it_was(runs):
    assert _write(runs, {"old": 1}, lambda db: snapshot_value(db, _VALUES)) == _VALUES


@pytest.mark.parametrize("stored", [None, {}, {"n": {"kept": "whole"}, "worker_args": {"a": [1]}}])
def test_a_merge_replaces_top_level_keys_only(runs, stored):
    merged = _write(runs, stored, lambda db: merged_snapshot(db, _VALUES))
    assert merged == {**(stored or {}), **_VALUES}


@pytest.mark.parametrize(
    "stored",
    [None, {"kind": "chat"}, {"worker_args": {"m": "x", "context": {"a": 1, "route": {"old": 1}}}}],
)
def test_a_context_patch_keeps_everything_around_it(runs, stored):
    patched = _write(runs, stored, lambda db: snapshot_with_context(db, {"route": {"new": "模式"}}))
    args = (stored or {}).get("worker_args", {})
    assert patched == {
        **(stored or {}),
        "worker_args": {**args, "context": {**args.get("context", {}), "route": {"new": "模式"}}},
    }


def test_saving_the_finished_turn_never_reads_the_stored_input(runs):
    journal = RunJournal(runs)
    history = [{"role": "user", "content": "长" * 1000}]
    journal.accept(
        run_id="r",
        message_id="m",
        chat_id="c",
        user_id="u",
        request_payload={},
        recovery_snapshot={"kind": "chat", "worker_args": {"session_messages": history}},
    )
    assert journal.claim("r", owner="w", lease_seconds=60)
    selected = []

    def record(_conn, _cursor, statement, *_args):
        if statement.lstrip().startswith("SELECT"):
            selected.append(statement)

    engine = runs.kw["bind"]
    event.listen(engine, "before_cursor_execute", record)
    try:
        receipt = journal.save_snapshot(
            "r",
            owner="w",
            phase="model_completed",
            safety="replayable",
            snapshot={"assistant_content": "答案"},
        )
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert selected and not any("recovery_snapshot" in statement for statement in selected)
    with runs() as db:
        run = db.get(ChatRun, "r")
        assert run.recovery_snapshot == {
            "kind": "chat",
            "worker_args": {"session_messages": history},
            "assistant_content": "答案",
        }
        assert (run.run_phase, run.snapshot_version) == (
            "model_completed",
            receipt.snapshot_version,
        )
