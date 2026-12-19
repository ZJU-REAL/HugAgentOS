from tests.orchestration.tool_effect_support import (
    ChatRun,
    MutableClock,
    ToolEffectJournal,
    ToolEffectLedger,
    begin_test_intent,
    effect_env,
)


def test_prune_settled_eventually_reclaims_needs_attention_runs(effect_env):
    """needs_attention 保留得更久，但不是永远。"""
    from core.db.models import HarnessEventLog
    from core.runs.tool_effects.retention import ATTENTION_RETENTION_FACTOR as _ATTENTION_RETENTION_FACTOR

    sessions, make_run = effect_env
    clock = MutableClock()
    ledger = ToolEffectJournal(sessions, clock=clock)
    make_run("run-attention")
    intent = begin_test_intent(
        ledger, "run-attention", tool_name="write", recovery_policy="never_replay", idempotency_key="prune-attention"
    )
    ledger.commit_result(intent.effect_id, run_owner="worker", claim_owner="invocation", result={"ok": True})
    with sessions() as db:
        run = db.get(ChatRun, "run-attention")
        run.status = "needs_attention"
        run.completed_at = clock.now
        db.add(HarnessEventLog(event_id="hev-attention", run_id="run-attention", event_seq=1, event_type="tool_result", phase="post", payload={}))
        db.commit()

    retention_days = 7
    clock.advance((retention_days + 1) * 24 * 3600)
    ledger.prune_settled(retention_days=retention_days)
    with sessions() as db:
        assert db.query(ToolEffectLedger).filter(ToolEffectLedger.run_id == "run-attention").count() > 0
        assert db.query(HarnessEventLog).filter(HarnessEventLog.run_id == "run-attention").count() == 1
        assert db.get(ChatRun, "run-attention").recovery_snapshot is not None

    clock.advance(retention_days * _ATTENTION_RETENTION_FACTOR * 24 * 3600)
    ledger.prune_settled(retention_days=retention_days)
    with sessions() as db:
        assert db.query(ToolEffectLedger).filter(ToolEffectLedger.run_id == "run-attention").count() == 0
        assert db.query(HarnessEventLog).filter(HarnessEventLog.run_id == "run-attention").count() == 0
        assert db.get(ChatRun, "run-attention").recovery_snapshot is None
