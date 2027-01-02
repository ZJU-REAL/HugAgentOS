"""Durable steer/follow-up/next-run queue contracts."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Barrier

import pytest
from core.chat.steering.queue import SteerClaimLost, SteerQueue, SteerQueueConflict
from core.foundation.db.models import ChatSession, ChatSteerQueueItem
from core.runs.journal.run_journal import RunJournal
from tests.db_support import file_engine, session_factory
from tests.orchestration.conftest import UtcClock


@pytest.fixture()
def queue_env(tmp_path):
    engine = file_engine(tmp_path / "steer-queue.sqlite", timeout=10)
    sessions = session_factory(engine)
    clock = UtcClock(datetime(2026, 8, 24, 8, 0, tzinfo=timezone.utc))
    with sessions() as db:
        db.add(ChatSession(chat_id="chat-1", user_id="user-1", title="test"))
        db.commit()
    run = RunJournal(sessions, clock=clock).accept(
        run_id="run-1", message_id="msg-1", chat_id="chat-1", user_id="user-1",
        request_payload={"kind": "chat"}, recovery_snapshot={"kind": "chat", "worker_args": {}},
    )
    yield SteerQueue(sessions, clock=clock), sessions, clock, run
    engine.dispose()


def _accept(queue: SteerQueue, steer_id: str, **kwargs):
    return queue.accept(
        target_run_id=kwargs.pop("target_run_id", "run-1"),
        chat_id="chat-1",
        user_id="user-1",
        steer_id=steer_id,
        message=kwargs.pop("message", f"instruction {steer_id}"),
        **kwargs,
    )


def _get_item(sessions, queue_id: str) -> ChatSteerQueueItem | None:
    with sessions() as db:
        return db.get(ChatSteerQueueItem, queue_id)


def _consume_handoff(sessions, **kwargs):
    with sessions() as db:
        selected = SteerQueue.consume_next_handoff_in_session(db, chat_id="chat-1", **kwargs)
        db.commit()
        return selected


def test_concurrent_accepts_allocate_unique_monotonic_sequence(queue_env):
    queue, _sessions, _clock, _run = queue_env
    barrier = Barrier(3)

    def accept(index: int):
        barrier.wait(timeout=5)
        return _accept(queue, f"concurrent-{index}", replace_latest=False)

    with ThreadPoolExecutor(max_workers=3) as pool:
        rows = list(pool.map(accept, range(3)))

    assert sorted(row.steer_seq for row in rows) == [1, 2, 3]
    assert len({row.queue_id for row in rows}) == 3


def test_same_id_is_idempotent_only_for_the_exact_same_semantics(queue_env):
    queue, sessions, _clock, _run = queue_env
    original = _accept(queue, "stable-id", replace_latest=False)
    assert _accept(queue, "stable-id", replace_latest=False).queue_id == original.queue_id

    RunJournal(sessions).accept(
        run_id="run-2", message_id="msg-2", chat_id="chat-1", user_id="user-1",
        request_payload={"kind": "chat"}, recovery_snapshot={"kind": "chat", "worker_args": {}},
    )
    for conflict_kwargs in (
        {"message": "edited after a lost response"},
        {"delivery_mode": "follow_up"},
        {"target_run_id": "run-2"},
    ):
        with pytest.raises(SteerQueueConflict):
            _accept(queue, "stable-id", replace_latest=False, **conflict_kwargs)


def test_claimed_item_is_redelivered_after_lease_expiry_and_applied_once(queue_env):
    queue, sessions, clock, _run = queue_env
    accepted = _accept(queue, "lease", replace_latest=False)
    assert queue.claim_next("run-1", owner="worker-a", lease_seconds=10).queue_id == accepted.queue_id
    assert queue.claim_next("run-1", owner="worker-b", lease_seconds=10) is None

    clock.advance(11)
    second = queue.claim_next("run-1", owner="worker-b", lease_seconds=10)
    assert (second.queue_id, second.delivery_attempt) == (accepted.queue_id, 2)

    with sessions() as db:
        assert queue.mark_applied_in_session(
            db, queue_id=accepted.queue_id, claim_owner="worker-b", applied_run_id="run-1", applied_operation_seq=4
        )
        db.commit()
    row = _get_item(sessions, accepted.queue_id)
    assert (row.status, row.applied_source_run_id, row.applied_operation_seq) == ("applied", "run-1", 4)

    with sessions() as db:
        with pytest.raises(SteerClaimLost):
            queue.mark_applied_in_session(
                db, queue_id=accepted.queue_id, claim_owner="worker-a", applied_run_id="run-1", applied_operation_seq=5
            )


def test_delivery_modes_are_ordered_but_only_steer_is_claimed_mid_run(queue_env):
    queue, _sessions, _clock, _run = queue_env
    steer = _accept(queue, "steer", delivery_mode="steer", replace_latest=False)
    follow_up = _accept(queue, "follow", delivery_mode="follow_up", replace_latest=False)
    next_run = _accept(queue, "next", delivery_mode="next_run", replace_latest=False)

    assert queue.claim_next("run-1", owner="worker", lease_seconds=30).queue_id == steer.queue_id
    assert [row.queue_id for row in queue.list_for_run("run-1")] == [steer.queue_id, follow_up.queue_id, next_run.queue_id]


def test_next_run_cannot_be_orphaned_after_target_completion(queue_env):
    queue, sessions, _clock, _run = queue_env
    journal = RunJournal(sessions)
    assert journal.claim("run-1", owner="finisher", lease_seconds=90)
    assert journal.complete("run-1", owner="finisher", status="completed")

    with pytest.raises(SteerQueueConflict):
        _accept(queue, "too-late", delivery_mode="next_run", replace_latest=False)
    with pytest.raises(SteerQueueConflict):
        _accept(queue, "unbound-next-run", target_run_id=None, message="must have a completion trigger", delivery_mode="next_run", replace_latest=False)
    assert queue.list_for_run("run-1") == []


def test_handoff_item_has_single_database_winner(queue_env):
    queue, sessions, _clock, _run = queue_env
    item = _accept(queue, "follow", delivery_mode="follow_up", replace_latest=False)
    barrier = Barrier(2)

    def consume(run_id: str):
        barrier.wait(timeout=5)
        selected = _consume_handoff(sessions, source_run_id="run-1", applied_run_id=run_id)
        return selected.queue_id if selected else None

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = list(pool.map(consume, ("run-next-a", "run-next-b")))

    assert winners.count(item.queue_id) == 1 and winners.count(None) == 1
    applied = _get_item(sessions, item.queue_id)
    assert applied.status == "applied"
    assert applied.applied_run_id in {"run-next-a", "run-next-b"}


def test_multiple_followups_stay_on_the_same_handoff_chain(queue_env):
    queue, sessions, _clock, _run = queue_env
    first = _accept(queue, "follow-1", delivery_mode="follow_up", replace_latest=False)
    second = _accept(queue, "follow-2", delivery_mode="follow_up", replace_latest=False)

    consumed_first = _consume_handoff(sessions, source_run_id="run-1", applied_run_id="run-next-1")
    consumed_second = _consume_handoff(sessions, source_run_id="run-next-1", root_run_id="run-1", applied_run_id="run-next-2")

    assert (consumed_first.queue_id, consumed_first.applied_source_run_id) == (first.queue_id, "run-1")
    assert (consumed_second.queue_id, consumed_second.applied_source_run_id) == (second.queue_id, "run-next-1")
    assert [item.queue_id for item in queue.list_for_run("run-next-1")] == [second.queue_id]


def test_cancel_preserves_row_and_prevents_delivery(queue_env):
    queue, sessions, _clock, _run = queue_env
    item = _accept(queue, "cancel", replace_latest=False)

    assert queue.cancel("run-1", "cancel") is True
    assert queue.claim_next("run-1", owner="worker", lease_seconds=30) is None
    assert _get_item(sessions, item.queue_id).status == "cancelled"


def test_expired_claim_can_be_cancelled_without_racing_a_live_worker(queue_env):
    queue, sessions, clock, _run = queue_env
    item = _accept(queue, "cancel-expired", replace_latest=False)
    assert queue.claim_next("run-1", owner="dead-worker", lease_seconds=10)

    assert queue.cancel("run-1", "cancel-expired") is False
    clock.advance(11)
    assert queue.cancel("run-1", "cancel-expired") is True
    assert queue.claim_next("run-1", owner="replacement", lease_seconds=10) is None
    assert _get_item(sessions, item.queue_id).status == "cancelled"


def test_a_steer_its_finished_run_leased_but_never_applied_is_handed_over(queue_env):
    queue, sessions, _clock, _run = queue_env
    accepted = _accept(queue, "leased", replace_latest=False)
    assert queue.claim_next("run-1", owner="worker-a", lease_seconds=90) is not None

    selected = _consume_handoff(sessions, source_run_id="run-1")

    assert selected is not None and selected.queue_id == accepted.queue_id
    row = _get_item(sessions, accepted.queue_id)
    assert (row.status, row.applied_source_run_id, row.lease_owner) == ("applied", "run-1", None)
    assert _consume_handoff(sessions, source_run_id="run-1") is None
