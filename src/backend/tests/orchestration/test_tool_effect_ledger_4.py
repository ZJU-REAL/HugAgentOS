from tests.orchestration.tool_effect_support import (
    Agent,
    AgentRuntimeState,
    ChatRun,
    FunctionTool,
    MutableClock,
    PermissionContext,
    PermissionMode,
    ReActConfig,
    RunJournal,
    TextBlock,
    ToolCallBlock,
    ToolCallLog,
    ToolChunk,
    ToolEffectJournal,
    ToolEffectLedger,
    ToolRecoveryRegistry,
    ToolResultState,
    Toolkit,
    UserMsg,
    asyncio,
    begin_test_intent,
    durable_adapter,
    effect_env,
    expire_leases,
    json,
    ledger_event_types,
    log_records,
    make_tool_model,
    pytest,
    recover_incomplete_tool_effects,
)


@pytest.mark.asyncio
async def test_public_reply_cancellation_stops_tool_without_late_terminal_write(effect_env):
    sessions, make_run = effect_env
    make_run("run-public-cancel")
    entered, release, side_effects = asyncio.Event(), asyncio.Event(), 0

    async def blocking_probe(value: int) -> ToolChunk:
        """Wait until the caller releases the test tool."""
        nonlocal side_effects
        entered.set()
        await release.wait()
        side_effects += value
        return ToolChunk(content=[TextBlock(text=f"value={value}")], state=ToolResultState.SUCCESS)

    model = make_tool_model(
        [([ToolCallBlock(id="cancel-call", name="blocking_probe", input='{"value":1}')], False)],
        model_name="blocking-tool", expected_tool="blocking_probe",
    )
    agent = Agent(
        name="ledger-cancel-seam", system_prompt="Use the blocking probe.", model=model,
        toolkit=Toolkit(tools=[FunctionTool(blocking_probe, is_concurrency_safe=False)]),
        middlewares=[durable_adapter(sessions)],
        state=AgentRuntimeState(run_id="run-public-cancel", journal_owner="worker", permission_context=PermissionContext(mode=PermissionMode.BYPASS)),
        react_config=ReActConfig(max_iters=2, interruption_raise_cancelled_error=True),
    )
    reply_task = asyncio.create_task(agent.reply(UserMsg(name="user", content="start")))
    await entered.wait()
    assert RunJournal(sessions).cancel("run-public-cancel", reason="test cancellation")
    reply_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(reply_task, timeout=5)
    release.set()
    await asyncio.sleep(0)
    assert side_effects == 0
    with sessions() as db:
        run = db.get(ChatRun, "run-public-cancel")
        assert (run.status, run.run_phase) == ("cancelled", "cancelled")
    assert ledger_event_types(sessions, run_id="run-public-cancel") == ["intent"]


@pytest.mark.asyncio
async def test_restart_sweep_classifies_replay_reconcile_and_never_replay(effect_env):
    sessions, make_run = effect_env
    clock = MutableClock()
    registry = ToolRecoveryRegistry()

    async def replay(_intent):
        return {"replayed": True}

    async def reconcile(_intent):
        return {"external_status": "committed"}

    registry.register("safe_read", "replay_safe", replayer=replay)
    registry.register("external_write", "reconcile", reconciler=reconcile)
    ledger = ToolEffectJournal(sessions, clock=clock)
    effects = {}
    for run_id, tool_name, policy in (
        ("run-sweep-replay", "safe_read", "replay_safe"),
        ("run-sweep-reconcile", "external_write", "reconcile"),
        ("run-sweep-never", "unknown_write", "never_replay"),
    ):
        make_run(run_id)
        effects[run_id] = begin_test_intent(
            ledger, run_id, claim_owner="crashed-tool", tool_name=tool_name,
            args={"target": run_id}, recovery_policy=policy, idempotency_key=f"key-{run_id}", lease_seconds=1,
        ).effect_id
    clock.advance(2)
    expire_leases(sessions, list(effects), now=clock())

    decisions = await recover_incomplete_tool_effects(journal=ledger, registry=registry)
    assert {(item.run_id, item.action) for item in decisions} == {
        ("run-sweep-replay", "replayed"),
        ("run-sweep-reconcile", "reconciled"),
        ("run-sweep-never", "needs_attention"),
    }
    with sessions() as db:
        assert db.get(ChatRun, "run-sweep-replay").status == "running"
        assert db.get(ChatRun, "run-sweep-reconcile").run_phase == "tool_result_committed"
        assert db.get(ChatRun, "run-sweep-never").status == "needs_attention"
        reconciled = db.query(ToolEffectLedger).filter(
            ToolEffectLedger.effect_id == effects["run-sweep-reconcile"], ToolEffectLedger.event_type == "result"
        ).one()
        assert reconciled.result_payload == {"external_status": "committed"}


@pytest.mark.asyncio
async def test_recovery_adapter_failure_does_not_starve_later_intent(effect_env):
    sessions, make_run = effect_env
    clock = MutableClock()
    registry = ToolRecoveryRegistry()

    async def broken(_intent):
        raise RuntimeError("temporary adapter outage")

    async def healthy(_intent):
        return {"ok": True}

    registry.register("broken_read", "replay_safe", replayer=broken)
    registry.register("healthy_read", "replay_safe", replayer=healthy)
    ledger = ToolEffectJournal(sessions, clock=clock)
    effects = []
    for run_id, tool_name in (("run-broken", "broken_read"), ("run-healthy", "healthy_read")):
        make_run(run_id)
        effects.append(
            begin_test_intent(
                ledger, run_id, claim_owner="crashed", tool_name=tool_name, args={"q": run_id}, lease_seconds=1
            ).effect_id
        )
    clock.advance(2)
    expire_leases(sessions, ["run-broken", "run-healthy"], now=clock())
    decisions = await recover_incomplete_tool_effects(journal=ledger, registry=registry)
    assert {(item.run_id, item.action) for item in decisions} == {("run-broken", "retry"), ("run-healthy", "replayed")}
    assert ledger.terminal_decision(effects[0]) is None
    assert ledger.terminal_decision(effects[1]).result == {"ok": True}
    assert "run-broken" not in {item.run_id for item in RunJournal(sessions, clock=clock).recover()}


@pytest.mark.asyncio
async def test_recovery_heartbeat_prevents_second_sweep_from_replaying_long_adapter(effect_env):
    sessions, make_run = effect_env
    make_run("run-long-recovery")
    ledger = ToolEffectJournal(sessions)
    intent = begin_test_intent(
        ledger, "run-long-recovery", claim_owner="crashed", tool_call_id="long-recovery-call",
        tool_name="long_read", args={"query": "slow"}, lease_seconds=1,
    )
    expire_leases(sessions, "run-long-recovery", effect_id=intent.effect_id)
    started, release, replays = asyncio.Event(), asyncio.Event(), 0

    async def replay(_intent):
        nonlocal replays
        replays += 1
        started.set()
        await release.wait()
        return {"ok": True}

    registry = ToolRecoveryRegistry()
    registry.register("long_read", "replay_safe", replayer=replay)
    sweep_kw = dict(journal=ledger, registry=registry, lease_seconds=1, heartbeat_interval=0.1)
    first = asyncio.create_task(recover_incomplete_tool_effects(**sweep_kw))
    await started.wait()
    await asyncio.sleep(1.1)
    assert await recover_incomplete_tool_effects(**sweep_kw) == []
    assert replays == 1
    release.set()
    assert [(item.effect_id, item.action) for item in await first] == [(intent.effect_id, "replayed")]


def test_tool_call_log_is_a_projection_linked_to_authoritative_effect(effect_env, monkeypatch):
    sessions, make_run = effect_env
    make_run("run-projection")
    ledger = ToolEffectJournal(sessions)
    intent = begin_test_intent(
        ledger, "run-projection", claim_owner="projection-invocation",
        tool_call_id="projection-call", args={"path": "/workspace/a.txt"},
    )
    ledger.commit_result(intent.effect_id, run_owner="worker", claim_owner="projection-invocation", result={"ok": True})

    monkeypatch.setattr(log_records, "SessionLocal", sessions)
    projection_secret = "projection-secret-token-123456"
    base_record = {"run_id": "run-projection", "chat_id": "chat-1", "user_id": "user-1", "tool_name": "Read", "status": "success"}
    log_records.write_tool_call_sync({
        **base_record,
        "tool_call_id": "projection-call",
        "tool_args": {
            "path": "/workspace/a.txt",
            "command": f"curl -H 'Authorization: Bearer {projection_secret}' https://x",
            "url": f"https://example.test/?token={projection_secret}",
            "callback": f"https://example.test/cb?password={projection_secret}",
        },
        "tool_result": "contents",
    })
    with sessions() as db:
        projection = db.query(ToolCallLog).one()
        assert (projection.effect_id, projection.id, projection.tool_result) == (intent.effect_id, intent.intent.result_id, "contents")
        assert projection_secret not in json.dumps(projection.tool_args)
        assert projection.tool_args["command"]["_withheld"] is True
        assert "[REDACTED]" in projection.tool_args["url"] and "[REDACTED]" in projection.tool_args["callback"]

    log_records.write_tool_call_sync({
        **base_record,
        "tool_call_id": "new-provider-call-after-recovery",
        "effect_id": intent.effect_id,
        "result_id": intent.intent.result_id,
        "tool_args": {"path": "/workspace/a.txt"},
        "tool_result": "replayed contents",
    })
    with sessions() as db:
        assert db.query(ToolCallLog).count() == 1
        projection = db.query(ToolCallLog).one()
        assert (projection.id, projection.tool_call_id, projection.tool_result) == (
            intent.intent.result_id, "new-provider-call-after-recovery", "replayed contents"
        )


def test_prune_settled_drops_only_old_rows_of_settled_runs(effect_env):
    from core.foundation.db.models import ChatRunOperation, HarnessEventLog, HarnessUsageAttempt

    sessions, make_run = effect_env
    clock = MutableClock()
    ledger = ToolEffectJournal(sessions, clock=clock)
    make_run("run-old")
    make_run("run-live", chat_id="chat-2")
    old = begin_test_intent(ledger, "run-old", tool_name="write", recovery_policy="never_replay", idempotency_key="prune-old")
    ledger.commit_result(old.effect_id, run_owner="worker", claim_owner="invocation", result={"ok": True})
    live = begin_test_intent(ledger, "run-live", tool_name="write", args={"path": "/tmp/b"}, recovery_policy="never_replay", idempotency_key="prune-live")

    with sessions() as db:
        db.get(ChatRun, "run-old").status = "completed"
        db.add(HarnessUsageAttempt(attempt_id="hat-old", run_id="run-old", attempt_seq=1, kind="tool", operation_name="write", status="success"))
        db.add(HarnessEventLog(event_id="hev-old", run_id="run-old", event_seq=1, event_type="tool_result", phase="post", payload={}))
        db.commit()
    clock.advance(8 * 24 * 3600)
    assert ledger.prune_settled() >= 4
    with sessions() as db:
        for model in (ToolEffectLedger, HarnessUsageAttempt, HarnessEventLog, ChatRunOperation):
            assert db.query(model).filter(model.run_id == "run-old").count() == 0
        assert db.query(ToolEffectLedger).filter(ToolEffectLedger.run_id == "run-live").count() == 1
        assert db.query(ChatRunOperation).filter(ChatRunOperation.run_id == "run-live").count() > 0
    assert ledger.pending_effect_ids() == [live.effect_id]


def test_prune_settled_eventually_reclaims_needs_attention_runs(effect_env):
    """needs_attention 保留得更久，但不是永远。"""
    from core.foundation.db.models import HarnessEventLog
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
