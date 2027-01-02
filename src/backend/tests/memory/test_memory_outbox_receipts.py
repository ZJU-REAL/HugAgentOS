import asyncio
from datetime import timedelta, timezone

import pytest
from sqlalchemy import event

from core.foundation.db.models import ChatMessage, MemoryOutbox, ProfileMemory
from core.foundation.infra.time import as_utc, utc_now
from core.memory import outbox as O
from core.memory.profile import service as profile_mod
from core.memory.context import MemoryContext
from core.memory.writing.router import ExtractorType
from core.memory.outbox import common as outbox_common
from core.memory.outbox import jobs as outbox_jobs
from core.memory.outbox import leases as outbox_leases
from core.memory.outbox import settlement as outbox_settlement
from core.memory.outbox import worker as outbox_worker
from tests.memory.outbox_test_support import (
    _configure_db,
    claim_and_detach,
    enqueue_candidate_job,
    enqueue_processing_settlement,
)


@pytest.mark.asyncio
async def test_profile_effect_receipt_preserves_written_result_after_crash(outbox_env, monkeypatch):
    factory = outbox_env()
    monkeypatch.setattr("core.memory.profile.service.record_sync", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("core.memory.profile.service._schedule_compact", lambda *_args: None)
    ctx = MemoryContext(user_id="u1", message_id="m-profile-receipt", write_enabled=True)
    job_id = enqueue_candidate_job(
        "parent", ctx, ExtractorType.IDENTITY, {"facts": [{"field": "name", "value": "小明"}]}
    )
    row = claim_and_detach(factory, job_id, "profile-crash")
    first_result = await outbox_jobs.process_candidate(row)
    assert first_result[0]["handle"] == "identity.name"
    outbox_leases.release_worker_leases("profile-crash")

    await O.drain_outbox(max_jobs=1, worker_id="profile-restart")

    with factory() as db:
        row = db.get(MemoryOutbox, job_id)
        assert row.status == "succeeded"
        assert row.result_json == first_result


@pytest.mark.asyncio
async def test_profile_compact_replays_receipt_without_second_llm_call(
    db_session, monkeypatch, patch_memory_settings
):
    factory = _configure_db(db_session, monkeypatch)
    patch_memory_settings(profile_mod, profile_max_chars=10)

    async def no_audit(*_args, **_kwargs):
        return None

    monkeypatch.setattr("core.memory.profile.service.audit_record", no_audit)
    calls = 0

    async def compact_llm(_content, _max_chars):
        nonlocal calls
        calls += 1
        return "abcdefghijk"  # Accepted by 1.1x guard, but still over max.

    monkeypatch.setattr("core.memory.profile.service._run_compact_llm", compact_llm)
    with factory() as db:
        db.add(ProfileMemory(user_id="u-compact", workspace_id="default", content_md="this profile is much too long"))
        db.commit()

    ctx = MemoryContext(user_id="u-compact", write_enabled=True, effect_id="compact-job")
    assert await profile_mod.compact(ctx) is True
    assert await profile_mod.compact(ctx) is True
    assert calls == 1


def test_settlement_card_and_job_ack_are_one_transaction(outbox_env):
    factory = outbox_env(reset_semaphore=False)
    settlement_id = enqueue_processing_settlement(
        factory, "m-card-atomic", "atomic-settler", extra_data={"evolution": {"state": "empty", "entries": []}}
    )
    fail_once = True

    def crash_before_commit(_session):
        nonlocal fail_once
        if fail_once:
            fail_once = False
            raise RuntimeError("simulated crash before atomic commit")

    event.listen(factory.class_, "before_commit", crash_before_commit)
    result = {
        "items": [{"handle": "identity.name"}],
        "failed": False,
        "summary": {"state": "settled", "entries": [{"handle": "identity.name", "text": "小明"}]},
    }
    with pytest.raises(RuntimeError, match="simulated crash"):
        outbox_settlement.finish_success(settlement_id, "atomic-settler", result)
    event.remove(factory.class_, "before_commit", crash_before_commit)

    with factory() as db:
        assert db.get(MemoryOutbox, settlement_id).status == "processing"
        assert db.query(ChatMessage).filter_by(message_id="m-card-atomic").one().extra_data["evolution"]["state"] == "empty"

    assert outbox_settlement.finish_success(settlement_id, "atomic-settler", result) == "m-card-atomic"
    with factory() as db:
        assert db.get(MemoryOutbox, settlement_id).status == "succeeded"
        assert db.query(ChatMessage).filter_by(message_id="m-card-atomic").one().extra_data["evolution"] == result["summary"]


@pytest.mark.asyncio
async def test_settlement_without_assistant_message_rolls_back_for_retry(outbox_env, monkeypatch):
    factory = outbox_env(reset_semaphore=False)
    settlement_id = enqueue_processing_settlement(factory, "m-card-missing", "missing-message-worker")

    async def fake_settlement(_row):
        return {"summary": {"state": "settled", "entries": []}}

    monkeypatch.setattr(outbox_jobs, "process_settlement", fake_settlement)
    await outbox_worker._process_claimed(settlement_id, "missing-message-worker")

    with factory() as db:
        row = db.get(MemoryOutbox, settlement_id)
        assert row.status == "retry"
        assert "assistant message is not durable" in row.last_error


def test_stale_settlement_owner_cannot_overwrite_card(outbox_env):
    factory = outbox_env(reset_semaphore=False)
    settlement_id = enqueue_processing_settlement(
        factory,
        "m-card-owner",
        "new-owner",
        attempts=2,
        extra_data={"evolution": {"state": "edited", "entries": []}},
    )
    stale = {"summary": {"state": "settled", "entries": [{"text": "stale"}]}}
    assert outbox_settlement.finish_success(settlement_id, "old-owner", stale) is None

    with factory() as db:
        row = db.get(MemoryOutbox, settlement_id)
        message = db.query(ChatMessage).filter_by(message_id="m-card-owner").one()
        assert row.status == "processing"
        assert row.lease_owner == "new-owner"
        assert message.extra_data["evolution"]["state"] == "edited"


@pytest.mark.asyncio
async def test_later_l2_effect_defers_without_spending_an_attempt(outbox_env, monkeypatch):
    factory = outbox_env()
    ctx = MemoryContext(user_id="u1", message_id="m-lane", write_enabled=True)
    older_id = enqueue_candidate_job("parent-old", ctx, ExtractorType.PROCEDURAL, {"procedures": [{"rule": "older", "strength": "strong"}]})
    later_id = enqueue_candidate_job("parent-new", ctx, ExtractorType.PROCEDURAL, {"procedures": [{"rule": "later", "strength": "strong"}]})
    due = utc_now() + timedelta(seconds=1)
    with factory() as db:
        older = db.get(MemoryOutbox, older_id)
        older.status, older.next_attempt_at = "retry", due
        db.commit()

    writes = 0

    async def fake_write(*_args):
        nonlocal writes
        writes += 1
        return []

    monkeypatch.setattr(outbox_jobs, "_write_candidate", fake_write)
    assert outbox_leases.claim_specific(later_id, "later-worker") is True
    await outbox_worker._process_claimed(later_id, "later-worker")

    assert writes == 0
    with factory() as db:
        later = db.get(MemoryOutbox, later_id)
        assert later.status == "retry"
        assert later.attempts == 0
        next_attempt = later.next_attempt_at if later.next_attempt_at.tzinfo else later.next_attempt_at.replace(tzinfo=timezone.utc)
        due_aware = due if due.tzinfo is not None else due.replace(tzinfo=timezone.utc)
        assert next_attempt >= due_aware

    await asyncio.sleep(1.05)
    order = []

    async def ordered_write(_extractor, data, _ctx):
        order.append(data["procedures"][0]["rule"])
        return []

    monkeypatch.setattr(outbox_jobs, "_write_candidate", ordered_write)
    assert await O.drain_outbox(max_jobs=2, worker_id="single-worker") == 2
    assert order == ["older", "later"]


@pytest.mark.asyncio
async def test_a_job_behind_a_crashed_one_does_not_spin(outbox_env, monkeypatch):
    """The claimed row keeps its past due time; it must not become a retry in 100 ms."""
    factory = outbox_env()
    ctx = MemoryContext(user_id="u1", message_id="m-crash", write_enabled=True)
    crashed, later = (
        enqueue_candidate_job(rule, ctx, ExtractorType.PROCEDURAL, {"procedures": [{"rule": rule}]}) for rule in ("a", "b")
    )
    assert outbox_leases.claim_specific(crashed, "crashed-worker")
    assert outbox_leases.claim_specific(later, "later-worker")
    before = utc_now()
    await outbox_worker._process_claimed(later, "later-worker")
    with factory() as db:
        row = db.get(MemoryOutbox, later)
        assert row.status == "retry" and as_utc(row.next_attempt_at) >= before + timedelta(seconds=0.9)


@pytest.mark.asyncio
async def test_waiting_for_vectors_to_be_embedded_again_spends_no_attempt(outbox_env, monkeypatch):
    factory = outbox_env()
    ctx = MemoryContext(user_id="u1", message_id="m-rebuild", write_enabled=True)
    job_id = enqueue_candidate_job("p", ctx, ExtractorType.PROCEDURAL, {"procedures": [{"rule": "r"}]})

    async def unavailable(*_args):
        raise RuntimeError("memory store unavailable")

    monkeypatch.setattr(outbox_jobs, "_write_candidate", unavailable)
    monkeypatch.setattr(outbox_worker, "vectors_unavailable", lambda: True)
    assert outbox_leases.claim_specific(job_id, "w")
    await outbox_worker._process_claimed(job_id, "w")
    with factory() as db:
        row = db.get(MemoryOutbox, job_id)
        assert (row.status, row.attempts) == ("retry", 0)


def test_the_settled_turns_text_is_not_kept_twice(outbox_env):
    factory = outbox_env(reset_semaphore=False)
    settlement_id = enqueue_processing_settlement(factory, "m-text", "w", extra_data={})
    with factory() as db:
        assert "user_message" in str([row.payload_json for row in db.query(MemoryOutbox)])
    result = {"items": [{"text": "secret"}], "failed": False, "summary": {"state": "settled", "entries": []}}
    assert outbox_settlement.finish_success(settlement_id, "w", result) == "m-text"
    with factory() as db:
        rows = db.query(MemoryOutbox).filter_by(message_id="m-text").all()
        assert len(rows) >= 2 and all(row.payload_json == {} and row.result_json is None for row in rows)
