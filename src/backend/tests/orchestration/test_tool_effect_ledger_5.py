"""Retention keeps what is read later; recovery and commits survive repeated trouble."""

import sqlalchemy as sa
from core.foundation.db.models import ChatRun, ToolEffectLease
from core.runs.tool_effects import recovery_claims, result_transactions
from sqlalchemy.exc import OperationalError
from tests.orchestration.tool_effect_support import (  # noqa: F401
    MutableClock, ToolEffectJournal, ToolRecoveryRegistry, begin_test_intent, effect_env, expire_leases,
    ledger_event_types, recover_incomplete_tool_effects,
)


def test_retention_clears_the_snapshot_once_and_nothing_else(effect_env):
    sessions, make_run = effect_env
    clock = MutableClock()
    make_run("run-old")
    ended = clock.now
    with sessions() as db:
        run = db.get(ChatRun, "run-old")
        run.status, run.completed_at, run.updated_at = "completed", ended, ended
        run.request_payload = {"kind": "chat", "message": "question", "request_origin": "api"}
        db.commit()
    clock.advance(8 * 24 * 3600)
    ledger = ToolEffectJournal(sessions, clock=clock)
    ledger.prune_settled()
    with sessions() as db:
        run = db.get(ChatRun, "run-old")
        assert run.recovery_snapshot is None
        assert run.request_payload == {"kind": "chat", "message": "question", "request_origin": "api"}
        assert run.updated_at == ended
        # Rows cleared by earlier versions hold a JSON null; they are settled once as well.
        db.execute(sa.text("UPDATE chat_runs SET recovery_snapshot = 'null'"))
        db.commit()
    assert [ledger.prune_settled(), ledger.prune_settled()] == [1, 0]


def test_the_same_request_id_argument_runs_again(effect_env):
    sessions, make_run = effect_env
    ledger = ToolEffectJournal(sessions)
    make_run("run-a")
    make_run("run-b")
    first = begin_test_intent(ledger, "run-a", args={"request_id": "job-1"})
    ledger.commit_result(first.effect_id, run_owner="worker", claim_owner="invocation", result="queued")
    assert begin_test_intent(ledger, "run-b", args={"request_id": "job-1"}).action == "execute"
    # A declared key still spans runs.
    keyed = begin_test_intent(ledger, "run-a", tool_call_id="k1", args={"idempotency_key": "k"})
    ledger.commit_result(keyed.effect_id, run_owner="worker", claim_owner="invocation", result="done")
    assert begin_test_intent(ledger, "run-b", tool_call_id="k2", args={"idempotency_key": "k"}).action == "known"


async def test_recovery_that_never_works_ends_in_needs_attention(effect_env, monkeypatch):
    sessions, make_run = effect_env
    monkeypatch.setattr(recovery_claims, "_MAX_ATTEMPTS", 3)
    clock = MutableClock()
    ledger = ToolEffectJournal(sessions, clock=clock)
    make_run("run-broken")
    effect = begin_test_intent(ledger, "run-broken", tool_name="broken", lease_seconds=1).effect_id
    with sessions() as db:
        db.get(ChatRun, "run-broken").writer_slot = "main"
        db.commit()
    registry = ToolRecoveryRegistry()
    registry.register("broken", "replay_safe", replayer=lambda intent: 1 / 0)
    actions = []
    for _ in range(4):
        clock.advance(400)
        expire_leases(sessions, "run-broken", now=clock())
        actions += [d.action for d in await recover_incomplete_tool_effects(journal=ledger, registry=registry)]
    assert actions == ["retry", "retry", "needs_attention"]
    assert ledger.terminal_decision(effect).action == "unknown"
    with sessions() as db:
        run = db.get(ChatRun, "run-broken")
        assert (run.status, run.writer_slot) == ("needs_attention", None)


async def test_unreplayable_effect_of_a_dead_worker_frees_the_chat(effect_env):
    sessions, make_run = effect_env
    clock = MutableClock()
    ledger = ToolEffectJournal(sessions, clock=clock)
    make_run("run-bash")
    begin_test_intent(ledger, "run-bash", tool_name="Bash", recovery_policy="never_replay", lease_seconds=1)
    with sessions() as db:
        db.get(ChatRun, "run-bash").writer_slot = "main"
        db.commit()
    clock.advance(400)
    expire_leases(sessions, "run-bash", now=clock())
    assert [d.action for d in await recover_incomplete_tool_effects(journal=ledger)] == ["needs_attention"]
    with sessions() as db:
        assert db.get(ChatRun, "run-bash").writer_slot is None


def test_a_lock_timeout_while_saving_a_result_is_retried(effect_env, monkeypatch):
    sessions, make_run = effect_env
    ledger = ToolEffectJournal(sessions)
    make_run("run-lock")
    effect = begin_test_intent(ledger, "run-lock").effect_id
    real, calls = result_transactions.locked_lease, []

    def busy_once(db, effect_id):
        calls.append(effect_id)
        if len(calls) == 1:
            raise OperationalError("SELECT", {}, Exception("canceling statement due to lock timeout"))
        return real(db, effect_id)

    monkeypatch.setattr(result_transactions, "locked_lease", busy_once)
    assert ledger.commit_result(effect, run_owner="worker", claim_owner="invocation", result={"ok": 1}) == {"ok": 1}
    assert ledger_event_types(sessions, run_id="run-lock") == ["intent", "result"]


def test_pending_effects_come_from_open_leases(effect_env):
    sessions, make_run = effect_env
    ledger = ToolEffectJournal(sessions)
    make_run("run-many")
    done = begin_test_intent(ledger, "run-many", tool_call_id="1").effect_id
    ledger.commit_result(done, run_owner="worker", claim_owner="invocation", result=1)
    still_open = begin_test_intent(ledger, "run-many", tool_call_id="2").effect_id
    with sessions() as db:
        assert db.get(ToolEffectLease, done).lease_expires_at is None
    assert ledger.pending_effect_ids() == [still_open]
