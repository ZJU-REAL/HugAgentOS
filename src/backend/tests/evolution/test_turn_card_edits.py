"""The card stays true after the user corrects a memory it reports."""

import pytest
from core.evolution.constants import METADATA_KEY
from core.evolution.settlement import settlement_store as SS
from core.evolution.settlement.settlement import settle_turn
from core.foundation.db.models.chat import ChatMessage, ChatSession
from core.memory.writing.writers import _LAYER_PROCEDURE
from tests.db_support import memory_engine, patch_session_local, session_factory


@pytest.fixture
def card(monkeypatch):
    """Settle message ``m1`` on the given handles; returns a reader of its stored card."""
    engine = memory_engine(tables=[ChatSession.__table__, ChatMessage.__table__])
    factory = patch_session_local(monkeypatch, session_factory(engine), SS)
    with factory() as session:
        session.add(ChatSession(chat_id="c1", user_id="u1", title="test"))
        session.add(ChatMessage(message_id="m1", chat_id="c1", role="assistant", content="hi"))
        session.commit()

    def read():
        with factory() as session:
            return session.get(ChatMessage, "m1").extra_data[METADATA_KEY]

    def settle(*handles):
        entries = [
            {"layer": _LAYER_PROCEDURE, "handle": handle, "text": "先核验主体"}
            for handle in handles
        ]
        SS.persist_summary("m1", settle_turn(message_id="m1", memory_entries=entries))
        return read

    yield settle
    engine.dispose()


def test_an_empty_settlement_is_persisted_so_polling_terminates(card):
    assert card()()["state"] == "empty"


def test_deleting_memories_removes_them_and_finally_the_card(card):
    read = card("a", "b")
    assert SS.drop_entry("m1", "a") is True
    assert [e["handle"] for e in read()["entries"]] == ["b"]
    assert read()["gain"] == 1
    # An entry-less card would render as an evolution that left nothing behind.
    assert SS.drop_entry("m1", "b") is True
    assert read()["state"] == "empty"


def test_editing_a_memory_updates_the_text_shown_on_the_card(card):
    read = card("a")
    assert SS.update_entry_text("m1", "a", "先核验主体，再取数") is True
    entry = read()["entries"][0]
    assert (entry["text"], entry["action"]) == ("先核验主体，再取数", "edited")


def test_acting_on_an_unknown_handle_changes_nothing(card):
    read = card("a")
    assert SS.drop_entry("m1", "nope") is False
    assert SS.update_entry_text("m1", "nope", "x") is False
    assert read()["entries"][0]["text"] == "先核验主体"
