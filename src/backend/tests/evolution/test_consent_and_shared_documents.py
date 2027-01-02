"""Backfilled history follows consent, and evolution writes only its own keys of shared documents."""

import pytest
from sqlalchemy import event

from core.foundation.db.models import ChatMessage, ChatSession, ToolCallLog, UserShadow
from core.foundation.db.models.evolution import EvolutionCandidate, EvolutionEpisode, EvolutionRelease
from core.evolution import backfill
from core.evolution.constants import METADATA_KEY, PREFS_KEY
from core.evolution.cycle.episode_views import load_episode_views
from core.evolution.cycle.candidates.prompt import active_prompt_fragments
from core.evolution.evidence import trace_assembler
from core.evolution.evidence.events import TraceSink
from core.evolution.release import personal_review
from core.evolution import prefs
from core.evolution.settlement import settlement_store
from core.evolution.settlement.memory_adapter import EvolutionMemorySettlement
from core.foundation.infra.time import utc_now


def _user(db, user_id, **metadata):
    db.add(UserShadow(user_id=user_id, user_center_id=user_id, username=user_id, extra_data=metadata))


def _answer(db, message_id, user_id, **metadata):
    chat_id = f"c-{message_id}"
    db.add(ChatSession(chat_id=chat_id, user_id=user_id, title="t"))
    db.flush()
    now = utc_now()
    db.add(ChatMessage(message_id=f"q-{message_id}", chat_id=chat_id, role="user", content="问题", chat_seq=1, created_at=now))
    db.add(
        ChatMessage(
            message_id=message_id, chat_id=chat_id, role="assistant", content="回答", chat_seq=2, created_at=now,
            usage={"prompt_tokens": 1, "completion_tokens": 1}, extra_data=metadata,
        )
    )
    db.add(ToolCallLog(id=f"t-{message_id}", chat_id=chat_id, message_id=message_id, tool_name="search", status="success"))


@pytest.fixture
def history(db, monkeypatch):
    monkeypatch.setattr(trace_assembler, "_count_existing_logs", lambda db, mid: {})
    monkeypatch.setattr("core.foundation.auth.edition.default_capability_layers_for_user", lambda *_a: ())
    _user(db, "agreed", **{PREFS_KEY: {"enabled": True}})
    _user(db, "silent")
    _user(db, "withheld", can_use_evolution=False, **{PREFS_KEY: {"enabled": True}})
    for user_id in ("agreed", "silent", "withheld", "deleted"):
        _answer(db, f"m-{user_id}", user_id)
    db.commit()


def test_backfill_shares_only_the_history_of_users_who_agreed(db, history):
    stats = backfill.backfill_episodes()
    assert (stats["created"], stats["complete"]) == (4, True)
    classes = dict(db.query(EvolutionEpisode.user_id, EvolutionEpisode.privacy_class))
    assert classes == {"agreed": "tenant", "silent": "private", "withheld": "private", "deleted": "private"}
    assert [view["user_id"] for view in load_episode_views()] == ["agreed"]


def test_an_episode_is_private_unless_its_caller_says_otherwise(db, history):
    trace_assembler.assemble_episode(TraceSink(message_id="other"))
    assert db.query(EvolutionEpisode.privacy_class).scalar() == "private"


def test_backfill_stops_at_its_time_cap_and_resumes(db, history):
    stopped = backfill.backfill_episodes(max_seconds=0)
    assert (stopped["created"], stopped["complete"]) == (0, False)
    assert backfill.backfill_episodes(max_seconds=60)["created"] == 4


def _meanwhile(db_factory, model, key, statement_part, change):
    """Run ``change`` on another session right after the code under test reads the document."""
    engine = db_factory.kw["bind"]
    done = []

    def after(_conn, _cursor, statement, *_rest):
        if statement.startswith("SELECT") and statement_part in statement and not done:
            done.append(1)
            with db_factory() as other:
                row = other.get(model, key)
                row.extra_data = {**(row.extra_data or {}), **change}
                other.commit()

    event.listen(engine, "after_cursor_execute", after)
    return lambda: event.remove(engine, "after_cursor_execute", after)


def test_saving_preferences_keeps_a_permission_change_made_meanwhile(db, db_factory):
    _user(db, "u1", can_use_api_key=True)
    db.commit()
    stop = _meanwhile(db_factory, UserShadow, "u1", "users_shadow", {"can_use_api_key": False})
    try:
        prefs.update_prefs("u1", {"enabled": True})
    finally:
        stop()
    db.expire_all()
    stored = db.get(UserShadow, "u1").extra_data
    assert stored["can_use_api_key"] is False and stored[PREFS_KEY]["enabled"] is True


@pytest.mark.parametrize("write", ["drop", "settle"])
def test_card_writes_keep_what_others_put_on_the_message(db, db_factory, write):
    card = {"state": "settled", "gain": 1, "entries": [{"handle": "h", "text": "x"}]}
    _answer(db, "m1", "u1", **{METADATA_KEY: card})
    db.commit()
    stop = _meanwhile(db_factory, ChatMessage, "m1", "chat_messages", {"feedback": "like"})
    try:
        if write == "drop":
            assert settlement_store.drop_entry("m1", "h") is True
        else:
            with db_factory() as session:
                EvolutionMemorySettlement().write_summary(session, "m1", {"state": "settled"})
                session.query(ChatMessage).count()  # whatever else that transaction reads
                session.commit()
    finally:
        stop()
    db.expire_all()
    stored = db.get(ChatMessage, "m1").extra_data
    assert stored["feedback"] == "like"
    assert stored[METADATA_KEY]["state"] == ("empty" if write == "drop" else "settled")


def test_settling_a_message_that_is_not_stored_yet_is_retried(db):
    with pytest.raises(RuntimeError):
        EvolutionMemorySettlement().write_summary(db, "missing", {"state": "settled"})


def test_the_summary_reports_memories_written_not_memories_read(db):
    _answer(db, "m1", "u1", **{METADATA_KEY: {"gain": 2}})
    _answer(db, "m2", "u1")
    for message_id in ("m1", "m2"):
        db.add(EvolutionEpisode(episode_id=f"e-{message_id}", message_id=message_id, user_id="u1"))
    db.commit()
    assert personal_review.summarise_contributions("u1")["memory_written"] == 2


def test_the_prompt_generator_sees_the_text_already_in_force(db):
    db.add(
        EvolutionCandidate(
            candidate_id="c", target_kind="prompt", target_asset_id="auto-prompt-1", operation="patch",
            ir={"changes": [{"fragment": "先核验主体"}]}, change_checksum="c",
        )
    )
    db.add(EvolutionRelease(release_id="r", candidate_id="c", target_kind="prompt", target_asset_id="auto-prompt-1", stage="active"))
    db.commit()
    assert active_prompt_fragments() == ["先核验主体"]


def test_other_peoples_newer_candidates_do_not_hide_mine(db, monkeypatch):
    monkeypatch.setattr(personal_review, "_PAGE", 3)

    def candidate(candidate_id, episode_id):
        db.add(
            EvolutionCandidate(
                candidate_id=candidate_id, target_kind="skill", target_asset_id=candidate_id, operation="new",
                ir={"changes": [{"tool_sequence": ["a", "b"]}]}, change_checksum=candidate_id,
                evidence_refs=[episode_id], risk_tier="low",
            )
        )
        db.commit()

    for user_id in ("me", "them"):
        db.add(EvolutionEpisode(episode_id=f"e-{user_id}", message_id=f"m-{user_id}", user_id=user_id))
    candidate("mine", "e-me")
    for i in range(7):
        candidate(f"theirs{i}", "e-them")
    assert [c["candidate_id"] for c in personal_review.pending_for_user("me")] == ["mine"]
    assert personal_review.pending_for_user("me", limit=1, candidate_id="theirs0") == []
    assert len(personal_review.pending_for_user("them")) == 7
