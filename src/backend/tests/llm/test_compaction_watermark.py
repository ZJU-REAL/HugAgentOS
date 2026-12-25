"""Regression tests for sequence-watermarked, CAS-safe compaction."""
from __future__ import annotations

import asyncio
import threading
import time

import core.db.engine as engine_mod
import pytest
from core.chat.compaction import service as S
from core.chat.compaction_types import CompactionCASConflict
from core.chat.service import ChatService
from core.db.models import ChatMessage, ChatSession
from core.db.repository.chat import ChatMessageRepository
from core.llm.constants import KIND_COMPACTION
from core.llm.context import compaction as C
from sqlalchemy.orm import sessionmaker
from tests.db_support import share_factory
from tests.llm.context_test_support import set_compaction

CHAT_ID = "chat_compaction_watermark"


@pytest.fixture
def svc(db_session, monkeypatch) -> ChatService:
    db_session.add(ChatSession(chat_id=CHAT_ID, user_id="u1", title="watermark"))
    db_session.commit()
    share_factory(monkeypatch, sessionmaker(bind=db_session.get_bind()))
    return ChatService(db_session)


def _message(svc: ChatService, message_id: str, role: str, content: str, *, extra_data=None) -> ChatMessage:
    row = {"message_id": message_id, "chat_id": CHAT_ID, "role": role, "content": content}
    if extra_data is not None:
        row["extra_data"] = extra_data
    return svc.message_repo.create(row)


def _add_checkpoint(svc: ChatService, summary: str, *, covered_seq: int):
    text = C.format_summary_text(summary)
    return svc.add_compaction_checkpoint(
        CHAT_ID, summary_text=text, replacement_history=[{"role": "user", "content": text}], covered_seq=covered_seq
    )


def _commit(svc: ChatService, snapshot, summary: str):
    text = C.format_summary_text(summary)
    return svc.commit_compaction_checkpoint(
        snapshot, owner="worker", summary_text=text,
        replacement_history=[{"role": "user", "content": text}], replacement_manifest={},
    )


def _checkpoints(db) -> list[ChatMessage]:
    return [
        row
        for row in db.query(ChatMessage).filter(ChatMessage.chat_id == CHAT_ID).all()
        if (row.extra_data or {}).get("kind") == KIND_COMPACTION
    ]


def _rendered_history(svc: ChatService) -> str:
    return "\n".join(C.render_content_for_summary(item["content"]) for item in S._load_history(svc, CHAT_ID))


def _patch_summary(monkeypatch, summary):
    async def fixed(history, *, timeout):
        return summary

    fn = fixed if isinstance(summary, str) else summary
    monkeypatch.setattr("core.chat.compaction.summary._summarize", fn)


def test_sqlite_two_session_sequence_allocation_serializes_without_collision(svc, db_session):
    make_session = sessionmaker(bind=db_session.get_bind())
    first_db, started, errors = make_session(), threading.Event(), []
    try:
        ChatMessageRepository(first_db).create(
            {"message_id": "concurrent-1", "chat_id": CHAT_ID, "role": "user", "content": "first"}, commit=False
        )

        def write_second() -> None:
            try:
                with make_session() as second_db:
                    started.set()
                    ChatMessageRepository(second_db).create(
                        {"message_id": "concurrent-2", "chat_id": CHAT_ID, "role": "assistant", "content": "second"}
                    )
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        worker = threading.Thread(target=write_second)
        worker.start()
        assert started.wait(timeout=1)
        time.sleep(0.1)
        first_db.commit()
        worker.join(timeout=3)
        assert not worker.is_alive() and errors == []
    finally:
        first_db.close()

    db_session.expire_all()
    rows = db_session.query(ChatMessage).filter(ChatMessage.chat_id == CHAT_ID).order_by(ChatMessage.chat_seq).all()
    assert [(row.message_id, row.chat_seq) for row in rows] == [("concurrent-1", 1), ("concurrent-2", 2)]


def test_replay_uses_chat_seq_when_created_at_is_identical(svc, db_session):
    first = _message(svc, "m1", "user", "before")
    second = _message(svc, "m2", "assistant", "answer")
    checkpoint = _add_checkpoint(svc, "first summary", covered_seq=second.chat_seq)
    tail = _message(svc, "m3", "user", "same-time tail")
    tail.created_at = checkpoint.created_at = first.created_at
    db_session.commit()

    rendered = _rendered_history(svc)
    assert "first summary" in rendered and "same-time tail" in rendered and "answer" not in rendered


def test_legacy_checkpoint_without_watermark_is_invalidated_and_rebuilt(svc):
    _message(svc, "m1", "user", "legacy source question")
    _message(svc, "m2", "assistant", "legacy source answer")
    _message(svc, "m3", "user", "arrived during legacy summary")
    legacy_text = C.format_summary_text("unsafe legacy summary")
    _message(
        svc,
        "legacy-checkpoint",
        "system",
        legacy_text,
        extra_data={"kind": KIND_COMPACTION, "replacement_history": [{"role": "user", "content": legacy_text}], "active": True},
    )

    assert svc.get_latest_compaction_checkpoint(CHAT_ID) is None
    snapshot = svc.acquire_compaction_snapshot(CHAT_ID, owner="migrator", lease_seconds=60)
    assert snapshot is not None
    assert (snapshot.base_checkpoint_id, snapshot.base_checkpoint_version, snapshot.base_covered_seq) == (None, 0, 0)
    assert snapshot.source_message_ids == ("m1", "m2", "m3")


def test_message_arriving_during_summary_stays_in_tail(svc, monkeypatch):
    _message(svc, "m1", "user", "snapshot question")
    _message(svc, "m2", "assistant", "snapshot answer")
    set_compaction(monkeypatch, keep_recent_tokens=0)

    async def summarize_then_insert(history, *, timeout):
        with engine_mod.SessionLocal() as other:
            _message(ChatService(other), "m3", "user", "arrived while summarizing")
        return "snapshot summary"

    _patch_summary(monkeypatch, summarize_then_insert)
    assert asyncio.run(S.run_post_turn_compaction(CHAT_ID)) is True
    checkpoint = svc.get_latest_compaction_checkpoint(CHAT_ID)
    assert checkpoint is not None and checkpoint.extra_data["covered_seq"] == 2
    assert any("arrived while summarizing" in str(item.get("content")) for item in S._load_history(svc, CHAT_ID))


def test_same_base_checkpoint_has_exactly_one_cas_winner(svc, db_session):
    source = _message(svc, "m1", "user", "source")
    snapshot = svc.acquire_compaction_snapshot(CHAT_ID, owner="worker", lease_seconds=60)
    assert snapshot is not None and snapshot.covered_seq == source.chat_seq
    _commit(svc, snapshot, "winner")
    with pytest.raises(CompactionCASConflict):
        _commit(svc, snapshot, "loser")
    checkpoints = _checkpoints(db_session)
    assert len(checkpoints) == 1 and checkpoints[0].extra_data["checkpoint_version"] == 1


def test_two_compactors_overlap_but_only_lease_holder_publishes(svc, db_session, monkeypatch):
    _message(svc, "m1", "user", "source")
    set_compaction(monkeypatch, keep_recent_tokens=0)
    summarizing, finish = asyncio.Event(), asyncio.Event()

    async def held_summary(history, *, timeout):
        summarizing.set()
        await finish.wait()
        return "winner"

    _patch_summary(monkeypatch, held_summary)

    async def overlap() -> tuple[bool, bool]:
        first = asyncio.create_task(S.run_post_turn_compaction(CHAT_ID))
        await asyncio.wait_for(summarizing.wait(), timeout=2)
        second = await S.run_post_turn_compaction(CHAT_ID)
        finish.set()
        return await first, second

    assert asyncio.run(overlap()) == (True, False)
    assert len(_checkpoints(db_session)) == 1


def test_history_rewrite_invalidates_lineage_and_fences_inflight_summary(svc):
    _message(svc, "m1", "user", "retained question")
    first_answer = _message(svc, "m2", "assistant", "retained answer")
    _add_checkpoint(svc, "first summary", covered_seq=first_answer.chat_seq)
    _message(svc, "m3", "user", "rewrite from here")
    _message(svc, "m4", "assistant", "soon deleted")
    stale = svc.acquire_compaction_snapshot(CHAT_ID, owner="worker", lease_seconds=60)
    assert stale is not None

    assert svc.delete_messages_from(CHAT_ID, "m3") >= 2
    assert svc.get_latest_compaction_checkpoint(CHAT_ID) is None
    with pytest.raises(CompactionCASConflict):
        _commit(svc, stale, "must not commit")

    rebuilt = svc.acquire_compaction_snapshot(CHAT_ID, owner="fresh", lease_seconds=60)
    assert rebuilt is not None and rebuilt.base_checkpoint_id is None and rebuilt.base_covered_seq == 0
    assert rebuilt.source_message_ids == ("m1", "m2")


def test_checkpoint_write_failure_is_explicit_and_emits_no_fake_notice(svc, monkeypatch):
    _message(svc, "m1", "user", "source")
    _patch_summary(monkeypatch, "summary")

    def unavailable(*args, **kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(ChatService, "commit_compaction_checkpoint", unavailable)

    assert asyncio.run(S.run_post_turn_compaction(CHAT_ID)) is False
    assert svc.get_latest_compaction_checkpoint(CHAT_ID) is None
    assert S.pop_compaction_notice(svc, CHAT_ID) is False


def test_pre_turn_rechecks_authoritative_snapshot_before_summarizing(svc, monkeypatch):
    _message(svc, "m1", "user", "small authoritative history")
    set_compaction(monkeypatch, token_limit=100)

    async def must_not_summarize(history, *, timeout):
        raise AssertionError("authoritative snapshot is below the threshold")

    _patch_summary(monkeypatch, must_not_summarize)
    stale_caller_history = [{"role": "tool", "content": [{"type": "tool_result", "name": "huge", "output": "x" * 100_000}]}]
    returned, compacted = asyncio.run(
        S.maybe_run_pre_turn_compaction(CHAT_ID, stale_caller_history, model_name="test-model", context_window=10_000)
    )
    assert compacted is False and returned == stale_caller_history
    assert svc.get_latest_compaction_checkpoint(CHAT_ID) is None


def test_rolling_compaction_keeps_one_lineage_without_duplicate_or_loss(svc, db_session, monkeypatch):
    _message(svc, "m1", "user", "round-one-question")
    _message(svc, "m2", "assistant", "round-one-answer-round-one-answer")
    set_compaction(monkeypatch, keep_recent_tokens=10)
    _patch_summary(monkeypatch, "round-one-summary")
    assert asyncio.run(S.run_post_turn_compaction(CHAT_ID)) is True
    _message(svc, "m3", "user", "round-two-question")
    _message(svc, "m4", "assistant", "round-two-answer")
    _patch_summary(monkeypatch, "round-two-summary")
    assert asyncio.run(S.run_post_turn_compaction(CHAT_ID)) is True

    rendered = _rendered_history(svc)
    assert rendered.count("round-two-question") == 1 and rendered.count("round-two-answer") == 1
    assert "round-two-summary" in rendered and "round-one-summary" not in rendered and "round-one-answer" not in rendered

    checkpoints = _checkpoints(db_session)
    assert len(checkpoints) == 2
    assert sum(bool((row.extra_data or {}).get("active")) for row in checkpoints) == 1
    latest = svc.get_latest_compaction_checkpoint(CHAT_ID)
    assert (latest.extra_data["checkpoint_version"], latest.extra_data["base_checkpoint_version"], latest.extra_data["covered_seq"]) == (2, 1, 5)
