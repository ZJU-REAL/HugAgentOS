from types import SimpleNamespace

import pytest
from core.evolution.settlement import settlement as evolution_settlement
from core.evolution.settlement import settlement_runner
from core.foundation.db.models import MemoryOutbox
from core.memory import outbox as O
from core.memory.context import MemoryContext
from core.memory.outbox import jobs as outbox_jobs
from core.memory.outbox import leases as outbox_leases
from core.memory.outbox import settlement as outbox_settlement
from core.memory.writing import pipeline as P
from core.memory.writing.router import ExtractorType
from sqlalchemy import event
from tests.memory.outbox_test_support import (
    _add_assistant_message,
    _configure_db,
    enqueue_candidate_job,
)


def _ctx(message_id: str, *, chat_id: str | None = None) -> MemoryContext:
    return MemoryContext(user_id="u1", chat_id=chat_id, message_id=message_id, write_enabled=True)


def test_wakeup_failure_does_not_reverse_durable_admission(outbox_env, monkeypatch):
    factory = outbox_env(reset_semaphore=False)
    reports, wakeups = [], []

    def fail_wakeup():
        wakeups.append(True)
        raise RuntimeError("loop closed")

    monkeypatch.setattr(O, "kick_outbox_drain", fail_wakeup)
    monkeypatch.setattr(P, "_report_settlement", lambda *_args, **kwargs: reports.append(kwargs))

    P.schedule_post_response_tasks(_ctx("m-wakeup"), "请记住我叫小明", "好的，我会记住。")

    with factory() as db:
        assert db.query(MemoryOutbox).filter_by(message_id="m-wakeup").one().status == "pending"
    assert reports == []
    assert wakeups == [True]


def test_an_idle_poll_writes_nothing(outbox_env):
    """Every worker polls each second, and a write locks the whole desktop database."""
    factory = outbox_env(reset_semaphore=False)
    statements = []
    engine = factory.kw["bind"]
    listen = lambda _conn, _cursor, sql, *_rest: statements.append(sql.split()[0])  # noqa: E731
    event.listen(engine, "before_cursor_execute", listen)
    try:
        assert outbox_leases.claim_next("idle") is None
    finally:
        event.remove(engine, "before_cursor_execute", listen)
    assert set(statements) == {"SELECT"}


@pytest.mark.asyncio
async def test_restart_worker_finishes_durable_write_and_settlement(outbox_env, monkeypatch):
    factory = outbox_env(reset_semaphore=False)
    O.enqueue_pipeline_job(_ctx("m-restart", chat_id="c1"), "请记住我叫小明", "好的，我会记住。")
    _add_assistant_message(factory, "m-restart")

    async def fake_extract(_payload):
        return {ExtractorType.IDENTITY: {"facts": [{"field": "name", "value": "小明"}]}}

    writes, settlements = [], []
    expected_entry = {
        "layer": "L1",
        "kind": "identity",
        "handle": "identity.name",
        "text": "小明",
        "action": "write",
    }

    async def fake_write(extractor, data, _ctx):
        writes.append((extractor, data))
        return [expected_entry]

    def record_settlement(message_id, items=None, failed=False):
        settlements.append((message_id, list(items or []), failed))
        return {"state": "failed" if failed else "settled", "entries": list(items or [])}

    monkeypatch.setattr(outbox_jobs, "_extract_candidates", fake_extract)
    monkeypatch.setattr(outbox_jobs, "_write_candidate", fake_write)
    monkeypatch.setattr(outbox_jobs, "_report_settlement", record_settlement)

    assert await O.drain_outbox(max_jobs=10, worker_id="restart-worker") == 3
    assert len(writes) == 1
    assert settlements == [("m-restart", [expected_entry], False)]
    with factory() as db:
        assert {row.status for row in db.query(MemoryOutbox).all()} == {"succeeded"}


@pytest.mark.asyncio
async def test_same_candidate_consumed_twice_writes_once(outbox_env, monkeypatch):
    factory = outbox_env(reset_semaphore=False)
    ctx = _ctx("m-idem")
    data = {"facts": [{"field": "name", "value": "小明"}]}
    first = enqueue_candidate_job("parent", ctx, ExtractorType.IDENTITY, data)
    assert first == enqueue_candidate_job("parent", ctx, ExtractorType.IDENTITY, data)

    writes = 0

    async def fake_write(_extractor, _data, _ctx):
        nonlocal writes
        writes += 1
        return []

    monkeypatch.setattr(outbox_jobs, "_write_candidate", fake_write)
    await O.drain_outbox(max_jobs=10, worker_id="w1")
    await O.drain_outbox(max_jobs=10, worker_id="w2")

    assert writes == 1
    with factory() as db:
        assert db.get(MemoryOutbox, first).status == "succeeded"


@pytest.mark.asyncio
async def test_gate_failure_retries_then_quarantines_and_settles_failed(outbox_env, monkeypatch):
    factory = outbox_env(reset_semaphore=False, outbox_max_attempts=2)
    job_id = O.enqueue_pipeline_job(
        _ctx("m-bad-gate"), "normal user turn", "normal assistant response"
    )
    _add_assistant_message(factory, "m-bad-gate")

    async def broken_gate(_payload):
        raise O.RetryableMemoryError("gate unavailable")

    settlements = []
    monkeypatch.setattr(outbox_jobs, "_extract_candidates", broken_gate)
    monkeypatch.setattr(
        outbox_jobs,
        "_report_settlement",
        lambda message_id, items=None, failed=False: (
            settlements.append((message_id, failed))
            or {"state": "failed", "entries": list(items or [])}
        ),
    )

    await O.drain_outbox(max_jobs=1, worker_id="w1")
    with factory() as db:
        assert db.get(MemoryOutbox, job_id).status == "retry"

    await O.drain_outbox(max_jobs=5, worker_id="w2")
    with factory() as db:
        row = db.get(MemoryOutbox, job_id)
        assert row.status == "quarantined"
        assert "gate unavailable" in row.last_error
    assert settlements == [("m-bad-gate", True)]


def test_final_ack_and_settlement_receipt_commit_together(outbox_env):
    factory = outbox_env(reset_semaphore=False)
    ctx = _ctx("m-atomic")
    pipeline_id = O.enqueue_pipeline_job(ctx, "remember this", "acknowledged")
    candidate_id = enqueue_candidate_job(
        pipeline_id, ctx, ExtractorType.IDENTITY, {"facts": [{"field": "name", "value": "小明"}]}
    )
    with factory() as db:
        db.get(MemoryOutbox, pipeline_id).status = "succeeded"
        candidate = db.get(MemoryOutbox, candidate_id)
        candidate.status, candidate.lease_owner, candidate.attempts = (
            "processing",
            "atomic-worker",
            1,
        )
        db.commit()

    assert outbox_settlement.finish_success(candidate_id, "atomic-worker", []) == "m-atomic"

    with factory() as db:
        settlements = (
            db.query(MemoryOutbox).filter_by(message_id="m-atomic", job_kind="settlement").all()
        )
        assert db.get(MemoryOutbox, candidate_id).status == "succeeded"
        assert len(settlements) == 1
        assert settlements[0].status == "pending"


def test_startup_reconciles_terminal_message_without_settlement(outbox_env):
    factory = outbox_env(reset_semaphore=False)
    pipeline_id = O.enqueue_pipeline_job(_ctx("m-reconcile"), "remember this", "acknowledged")
    with factory() as db:
        db.get(MemoryOutbox, pipeline_id).status = "succeeded"
        db.commit()

    assert O.reconcile_settlement_jobs() == 1
    assert O.reconcile_settlement_jobs() == 0
    with factory() as db:
        assert (
            db.query(MemoryOutbox)
            .filter_by(message_id="m-reconcile", job_kind="settlement")
            .count()
            == 1
        )


def test_durable_settlement_overwrites_a_watchdog_result(db_session, monkeypatch):
    _configure_db(db_session, monkeypatch)
    settlement_runner.reset_for_tests()
    settlement_runner._settled["m-watchdog"] = None
    summary = SimpleNamespace(
        to_dict=lambda: {"state": "settled", "entries": [{"handle": "identity.name"}]}
    )
    monkeypatch.setattr(evolution_settlement, "settle_turn", lambda **_kwargs: summary)

    result = outbox_jobs._report_settlement(
        "m-watchdog",
        items=[{"layer": "L1", "handle": "identity.name", "text": "小明"}],
        failed=False,
    )

    assert result["state"] == "settled"
    assert result["entries"][0]["handle"] == "identity.name"
    settlement_runner.reset_for_tests()
