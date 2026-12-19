"""Stored model_steps records are migrated to the canonical shape once.

Replay expands a stored record as is. These are the legacy shapes the read-time
repair used to fix on every turn; after the migration each replays exactly as
the repair rendered it, and a second run changes nothing.
"""

from __future__ import annotations

import copy

import pytest
from sqlalchemy import event, text

from core.chat.compaction.history import normalize_rows
from core.db import model_steps_upgrade
from core.db.model_steps_upgrade import canonicalize_stored_model_steps
from core.db.models import ChatMessage, ChatSession
from tests.db_support import memory_engine, session_factory

_MISSING = "[tool result was not recorded; execution outcome is unknown (possibly interrupted)]"
_LEGACY_INTERRUPTED = "[tool call was interrupted before it returned a result]"


def _assistant(*blocks):
    return {"schema": "harness.steps.v1", "kind": "assistant", "provider": "deepseek",
            "model": "deepseek-v4", "protocol": "openai_chat", "blocks": list(blocks)}


def _call(call_id, name="search"):
    return {"type": "tool_call", "id": call_id, "name": name, "input": "{}"}


def _result(call_id, output, state="success", name="search"):
    return {"schema": "harness.steps.v1", "kind": "tool_result",
            "blocks": [{"type": "tool_result", "id": call_id, "name": name, "output": output, "state": state}]}


def _text(value):
    return {"type": "text", "text": value}


# message_id -> (stored legacy record, replayed rows as role/(id, output) the old read-time repair produced)
LEGACY = {
    "late-result": (
        [_assistant(_call("plan", "update_plan")), _assistant(_text("answer")), _result("plan", "real", name="update_plan")],
        [("assistant", None), ("tool", [("plan", "real")]), ("assistant", None)],
    ),
    "missing-middle": (
        [_assistant(_call("plan", "update_plan")), _assistant(_call("s")), _result("s", "found"), _assistant(_text("ok"))],
        [("assistant", None), ("tool", [("plan", _MISSING)]), ("assistant", None), ("tool", [("s", "found")]),
         ("assistant", None)],
    ),
    "parallel-partial": (
        [_assistant(_call("a", "update_plan"), _call("b")), _result("b", "success"), _assistant(_text("answer"))],
        [("assistant", None), ("tool", [("b", "success"), ("a", _MISSING)]), ("assistant", None)],
    ),
    "dead-run-tail": (
        [_assistant(_text("let me look"), _call("c1"))],
        [("assistant", None), ("tool", [("c1", _MISSING)])],
    ),
    "legacy-interrupted-text": (
        [_assistant(_call("plan", "update_plan")), _assistant(_text("answer")),
         _result("plan", _LEGACY_INTERRUPTED, state="interrupted", name="update_plan")],
        [("assistant", None), ("tool", [("plan", _MISSING)]), ("assistant", None)],
    ),
    "legacy-orphan-text": (
        [_result("zz", _LEGACY_INTERRUPTED, state="interrupted"), _assistant(_text("answer"))],
        [("tool", [("zz", _MISSING)]), ("assistant", None)],
    ),
    "invalid-blocks": (
        [_assistant(_text("a"), "junk"), {"schema": "harness.steps.v1", "kind": "assistant", "blocks": ["junk"]},
         _assistant(_call("c1")), _result("c1", "r")],
        [("assistant", None), ("assistant", None), ("assistant", None), ("tool", [("c1", "r")])],
    ),
}
CANONICAL = [_assistant(_call("c1")), _result("c1", "r"), _assistant(_text("done"))]


def _shape(rows):
    return [
        (row["role"], [(b["id"], b["output"]) for b in row["content"]] if row["role"] == "tool" else None)
        for row in rows
    ]


@pytest.fixture
def db():
    engine = memory_engine(tables=[ChatSession.__table__, ChatMessage.__table__])
    sessions = session_factory(engine)
    with sessions() as session:
        session.add(ChatSession(chat_id="c", user_id="u"))
        seq = 0
        for message_id, (record, _) in LEGACY.items():
            seq += 1
            session.add(ChatMessage(message_id=message_id, chat_id="c", chat_seq=seq, role="assistant",
                                    content="", model_steps=copy.deepcopy(record), extra_data={}))
        session.add(ChatMessage(message_id="canonical", chat_id="c", chat_seq=seq + 1, role="assistant",
                                content="", model_steps=copy.deepcopy(CANONICAL), extra_data={}))
        session.add(ChatMessage(message_id="json-null", chat_id="c", chat_seq=seq + 2, role="assistant",
                                content="plain", model_steps=None, extra_data={}))
        session.add(ChatMessage(message_id="user", chat_id="c", chat_seq=seq + 3, role="user",
                                content="hi", extra_data={}))
        session.commit()
    yield engine, sessions


def test_legacy_records_replay_as_the_old_repair_did_after_one_migration(db, monkeypatch):
    engine, sessions = db
    monkeypatch.setattr(model_steps_upgrade, "_BATCH_ROWS", 2)  # cross several batches
    with engine.begin() as conn:
        assert canonicalize_stored_model_steps(conn) == len(LEGACY)

    with sessions() as session:
        for message_id, (_, expected) in LEGACY.items():
            row = session.get(ChatMessage, message_id)
            assert _shape(normalize_rows([row])) == expected, message_id
        assert session.get(ChatMessage, "canonical").model_steps == CANONICAL
        assert normalize_rows([session.get(ChatMessage, "json-null")]) == [
            {"role": "assistant", "content": [{"type": "text", "text": "plain"}]}
        ]


def test_second_run_finds_nothing_and_rewrites_nothing(db):
    engine, _ = db
    with engine.begin() as conn:
        canonicalize_stored_model_steps(conn)
    updates = []
    event.listen(engine, "before_cursor_execute",
                 lambda conn, cursor, statement, *a: updates.append(statement)
                 if statement.lstrip().upper().startswith("UPDATE") else None)
    with engine.begin() as conn:
        assert canonicalize_stored_model_steps(conn) == 0
    assert updates == []


def test_database_without_chat_tables_is_a_no_op():
    engine = memory_engine(tables=[])
    with engine.begin() as conn:
        assert canonicalize_stored_model_steps(conn) == 0
        assert conn.execute(text("select 1")).scalar() == 1


def test_unmigrated_rows_replay_the_same_as_migrated_ones(db):
    """A database that has not run the migration yet (SQLite before its startup
    step, or a row a writer stored out of shape) is shown the same history."""
    _, sessions = db
    with sessions() as session:
        for message_id, (_, expected) in LEGACY.items():
            assert _shape(normalize_rows([session.get(ChatMessage, message_id)])) == expected, message_id


@pytest.mark.parametrize("message_id", [*LEGACY, "canonical"])
def test_the_shape_check_is_sound_and_migrated_records_pass_it(message_id, monkeypatch):
    from core.llm.runtime import model_steps

    rebuilt = []
    original = model_steps.stored_record
    monkeypatch.setattr(
        model_steps, "stored_record", lambda record: rebuilt.append(1) or original(record)
    )

    def replay_rebuilds(record) -> bool:
        rebuilt.clear()
        model_steps.replay_rows(record)
        return bool(rebuilt)

    record = LEGACY[message_id][0] if message_id in LEGACY else CANONICAL
    upgraded = original(record)
    # A record replay does not rebuild must already be in the stored shape.
    if not replay_rebuilds(record):
        assert upgraded == record
    assert original(upgraded) == upgraded
    # After the migration rows pass, so replay never rebuilds them. A result with
    # no call at all stays where it was recorded and keeps failing the check; such
    # a row is rebuilt on read, to the same rows.
    assert replay_rebuilds(upgraded) == (message_id == "legacy-orphan-text")


@pytest.mark.parametrize("message_id", [*LEGACY, "canonical"])
def test_frozen_migration_rule_matches_the_runtime_rule_it_was_copied_from(message_id):
    """The migration carries its own copy of the rule; when it shipped, the copy and
    the runtime's ``stored_record`` wrote the same records."""
    from core.llm.runtime.model_steps import stored_record

    record = LEGACY[message_id][0] if message_id in LEGACY else CANONICAL
    assert model_steps_upgrade._upgraded(copy.deepcopy(record)) == stored_record(copy.deepcopy(record))


def test_migration_does_not_import_runtime_logic():
    """A later change to the runtime rule must not change what the migration writes."""
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(model_steps_upgrade))
    imported = {
        node.module if isinstance(node, ast.ImportFrom) else alias.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    assert not {name for name in imported if name and name.startswith("core")}


def test_sqlite_startup_runs_the_migration_once(db, monkeypatch):
    """SQLite skips alembic: the startup data repair rewrites the rows once and
    records it, so later starts do not scan ``chat_messages`` again."""
    from core.db import data_repair
    from core.db.models import ContentBlock, UserShadow

    engine, sessions = db
    ContentBlock.__table__.create(engine)
    UserShadow.__table__.create(engine)
    runs = []
    monkeypatch.setattr(data_repair, "_ONCE_STEPS", tuple(
        (marker, (lambda conn: runs.append(1) or canonicalize_stored_model_steps(conn))
         if marker == "data-repair:stepscanon01" else step)
        for marker, step in data_repair._ONCE_STEPS
    ))
    with engine.begin() as conn:
        assert data_repair.run_data_repairs_once(conn) is True
    with engine.begin() as conn:
        assert data_repair.run_data_repairs_once(conn) is False
    assert runs == [1]
    with sessions() as session:
        for message_id, (_, expected) in LEGACY.items():
            row = session.get(ChatMessage, message_id)
            assert _shape(normalize_rows([row])) == expected, message_id
            assert row.model_steps == model_steps_upgrade._upgraded(LEGACY[message_id][0]), message_id
