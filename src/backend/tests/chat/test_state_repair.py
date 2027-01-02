"""``chatstate01``: summaries that hide history are dropped, sound ones and their tail stay."""

from datetime import timedelta

import pytest
from core.foundation.db.upgrades import chat_state_repair as state_repair
from core.chat.compaction.service import load_history
from core.chat.admission.sequencer import ChatSequencer
from core.chat.service import ChatService
from core.foundation.db.models import ChatCompactionState, ChatMessage, ChatRun, ChatSession, MessageFeedback, UserShadow
from core.foundation.infra.time import utc_now
from sqlalchemy import text, update
from tests.run_support import add_checkpoint


@pytest.fixture
def db(db_session):
    db_session.add(UserShadow(user_id="u1", username="u1"))
    db_session.commit()
    db_session.execute(text(f"DROP INDEX IF EXISTS {state_repair._FEEDBACK_INDEX}"))
    db_session.commit()
    yield db_session
    db_session.rollback()
    db_session.execute(text(f"DROP INDEX IF EXISTS {state_repair._FEEDBACK_INDEX}"))
    db_session.commit()


def _repair(db):
    db.commit()
    with db.get_bind().connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        state_repair.repair_chat_state(conn)
    db.expire_all()


def _chat(db, chat_id: str, *, question: str = "question 2", finished_after: bool = False, phase: str = "post_turn"):
    """Two turns and a summary covering both, taken before or after the second answer was complete."""
    db.add(ChatSession(chat_id=chat_id, user_id="u1", title="t"))
    db.commit()
    svc = ChatService(db)
    svc.add_message(chat_id, "user", "EARLY QUESTION")
    svc.add_message(chat_id, "assistant", "EARLY ANSWER")
    run = ChatSequencer(db).accept_main_run(chat_id=chat_id, user_id="u1", user_content=question, request_payload={}).run
    run.status, run.writer_slot, run.completed_at = "completed", None, utc_now() - timedelta(hours=1)
    db.commit()
    db.query(ChatMessage).filter_by(message_id=run.message_id).update({"content": "FINAL ANSWER"})
    db.commit()
    checkpoint = add_checkpoint(svc, chat_id, summary_text="SUMMARY", replacement_history=[{"role": "user", "content": "SUMMARY"}],
        replacement_manifest={"phase": phase},
    )
    if finished_after:
        db.query(ChatRun).filter_by(run_id=run.run_id).update({"completed_at": utc_now() + timedelta(hours=1)})
        db.commit()
    return checkpoint


def _state(db, chat_id):
    state = db.get(ChatCompactionState, chat_id)
    return state.active_checkpoint_id, state.covered_seq


def test_only_summaries_that_hide_something_are_dropped(db):
    sound = _chat(db, "sound").message_id
    command = _chat(db, "command", question="/compact", finished_after=True).message_id
    _chat(db, "mid", phase="mid_turn")
    _chat(db, "overtaken", finished_after=True)
    _chat(db, "orphaned")
    db.query(ChatCompactionState).filter_by(chat_id="orphaned").update({"active_checkpoint_id": None})
    # An edit removed the first summary, then a second one was taken over the tail alone.
    first = _chat(db, "edited")
    ChatService(db).add_message("edited", "user", "later")
    add_checkpoint(ChatService(db), "edited", summary_text="S2", replacement_history=[{"role": "user", "content": "S2"}],
    )
    # The same, with the first summary still there: an ordinary second compaction.
    _chat(db, "rolled")
    ChatService(db).add_message("rolled", "user", "later")
    rolled = add_checkpoint(ChatService(db), "rolled", summary_text="S2", replacement_history=[{"role": "user", "content": "S2"}],
    ).message_id
    db.query(ChatMessage).filter_by(message_id=first.message_id).delete()

    for _ in range(2):  # Running it again changes nothing.
        _repair(db)
        assert _state(db, "sound")[0] == sound and _state(db, "command")[0] == command and _state(db, "rolled")[0] == rolled
        for chat_id in ("mid", "overtaken", "orphaned", "edited"):
            assert _state(db, chat_id) == (None, 0), chat_id
            history = str(load_history(ChatService(db), chat_id))
            assert "EARLY QUESTION" in history and "FINAL ANSWER" in history
    assert ChatService(db).acquire_compaction_snapshot("edited", owner="w", lease_seconds=5).covered_seq > 0


def test_emptied_previews_come_back(db):
    db.add(ChatSession(chat_id="c", user_id="u1", title="t"))
    db.flush()
    for index in range(120):
        db.add(ChatMessage(message_id=f"m{index}", chat_id="c", role="assistant", content="", tool_calls=[{"result": "x" * 3000}]))
    db.add(ChatMessage(message_id="plain", chat_id="c", role="user", content="hi"))
    db.commit()
    db.execute(update(ChatMessage).values(tool_calls_display=None))
    _repair(db)
    assert db.get(ChatMessage, "m119").tool_calls_display[0]["result_truncated"]
    assert db.query(ChatMessage).filter(ChatMessage.tool_calls_display.is_not(None)).count() == 120


def test_the_latest_of_two_evaluations_is_kept(db):
    db.add(ChatSession(chat_id="c", user_id="u1", title="t"))
    db.flush()
    db.add(ChatMessage(message_id="m", chat_id="c", role="assistant", content=""))
    db.flush()
    now = utc_now()
    for verdict, age, user in (("reject", 1, "u1"), ("adopt", 0, "u1"), ("revise", 2, None), ("adopt", 3, None)):
        db.add(MessageFeedback(message_id="m", chat_id="c", user_id=user, rating="like", verdict=verdict, updated_at=now - timedelta(hours=age)))
    _repair(db)
    _repair(db)
    assert [row.verdict for row in db.query(MessageFeedback).filter_by(user_id="u1")] == ["adopt"]
    assert db.query(MessageFeedback).count() == 3  # Those of deleted users are left alone.
