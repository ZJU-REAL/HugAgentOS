"""What one chat turn costs in database statements, and that its shortcuts read the same facts."""

import json
from contextlib import contextmanager

import core.chat.compaction.service as compaction
import pytest
from core.chat.admission.sequencer import ChatSequencer
from core.chat.admission.session_context import load_accepted_messages, load_session_messages
from core.chat.service import ChatService
from core.foundation.db.models import ChatCompactionState, ChatRun
from core.runs.journal.run_journal import RunJournal
from core.runs.journal.types import RunJournalError, RunLeaseLost, RunNotFound
from sqlalchemy import event
from tests.run_support import add_checkpoint


@contextmanager
def statements(sessions):
    engine, seen = sessions.kw["bind"], []

    def record(_conn, _cursor, statement, *_args):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


def _accept(db, text="next"):
    return (
        ChatSequencer(db)
        .accept_main_run(chat_id="chat-1", user_id="user-1", user_content=text, request_payload={})
        .run
    )


def test_a_claim_and_an_event_reservation_are_single_updates(chat_run_env):
    with chat_run_env() as db:
        run_id = _accept(db).run_id
    journal = RunJournal(chat_run_env)
    with statements(chat_run_env) as claim:
        assert journal.start(run_id, owner="w", lease_seconds=60) is not None
    assert [s.split()[0] for s in claim] == ["SELECT", "UPDATE", "UPDATE", "INSERT"]
    with statements(chat_run_env) as reserve:
        assert journal.allocate_event_offset(run_id, owner="w", count=64) == 1
    assert len(reserve) == 1
    assert journal.allocate_event_offset(run_id, owner="w") == 65

    with pytest.raises(RunLeaseLost):
        journal.allocate_event_offset(run_id, owner="other")
    with pytest.raises(RunNotFound):
        journal.allocate_event_offset("missing", owner="w")
    with pytest.raises(RunJournalError, match="not terminal"):
        journal.allocate_event_offset(run_id, terminal=True)
    assert journal.start(run_id, owner="late", lease_seconds=60) is None


@pytest.mark.parametrize("compacted", ["never", "state", "legacy"])
def test_the_opening_asks_once_and_finds_the_same_checkpoint(chat_run_env, compacted):
    with chat_run_env() as db:
        svc = ChatService(db)
        svc.add_message("chat-1", "user", "q")
        svc.add_message("chat-1", "assistant", "a")
        if compacted != "never":
            add_checkpoint(
                svc,
                "chat-1",
                summary_text="S",
                replacement_history=[{"role": "user", "content": "S"}],
            )
        if compacted == "legacy":
            db.query(ChatCompactionState).delete()
            db.commit()
    with chat_run_env() as db, statements(chat_run_env) as seen:
        svc = ChatService(db)
        checkpoint = svc.get_latest_compaction_checkpoint("chat-1")
        assert (checkpoint.content if checkpoint else None) == (
            None if compacted == "never" else "S"
        )
        assert len(seen) == (2 if compacted == "legacy" else 1)
    with chat_run_env() as db:
        assert compaction.pop_compaction_notice(ChatService(db), "chat-1") is (compacted != "never")
    with chat_run_env() as db:
        assert compaction.pop_compaction_notice(ChatService(db), "chat-1") is False


def test_an_accepted_run_starts_from_the_history_an_access_checked_read_gives(chat_run_env):
    with chat_run_env() as db:
        svc = ChatService(db)
        svc.add_message("chat-1", "user", "first")
        svc.add_message("chat-1", "assistant", "answer")
        run = _accept(db)
        started = load_accepted_messages(svc, run)
        assert started == load_session_messages(svc, "chat-1", "user-1")
        assert json.dumps(started[-1]) == json.dumps({"role": "user", "content": "next"})
        assert db.get(ChatRun, run.run_id).status == "pending"
