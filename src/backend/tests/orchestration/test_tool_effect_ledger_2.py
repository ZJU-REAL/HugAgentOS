from tests.orchestration.tool_effect_support import (
    Barrier,
    ChatRun,
    MutableClock,
    RunJournal,
    ThreadPoolExecutor,
    ToolCall,
    ToolEffectError,
    ToolEffectGateway,
    ToolEffectJournal,
    ToolEffectLedger,
    ToolIntent,
    ToolOutcomeUnknown,
    ToolRecoveryRegistry,
    _plain_replay_args,
    asyncio,
    begin_test_intent,
    effect_env,
    execute_tool,
    expire_leases,
    ledger_event_types,
    pytest,
    recover_incomplete_tool_effects,
)


@pytest.mark.asyncio
async def test_startup_replayer_does_not_alias_a_later_same_args_provider_call(effect_env):
    sessions, make_run = effect_env
    make_run("run-startup-replay")
    clock = MutableClock()
    replayed = 0

    async def replay(_intent):
        nonlocal replayed
        replayed += 1
        return {"from_adapter": True}

    registry = ToolRecoveryRegistry()
    registry.register("safe_read", "replay_safe", replayer=replay)
    ledger = ToolEffectJournal(sessions, clock=clock)
    original = begin_test_intent(
        ledger,
        "run-startup-replay",
        claim_owner="crashed",
        tool_call_id="old-provider-id",
        tool_name="safe_read",
        args={"query": "same"},
        lease_seconds=1,
    )
    clock.advance(2)
    expire_leases(sessions, "run-startup-replay", now=clock())
    decisions = await recover_incomplete_tool_effects(journal=ledger, registry=registry)
    assert [(item.effect_id, item.action) for item in decisions] == [
        (original.effect_id, "replayed")
    ]
    assert RunJournal(sessions, clock=clock).claim(
        "run-startup-replay", owner="new-worker", lease_seconds=300
    )
    invoked = 0

    async def later_call():
        nonlocal invoked
        invoked += 1
        return {"wrong": True}

    outcome = await ToolEffectGateway(ledger, registry).execute_outcome(
        ToolCall(
            run_id="run-startup-replay",
            owner="new-worker",
            tool_call_id="new-provider-id",
            tool_name="safe_read",
            args={"query": "same"},
        ),
        later_call,
    )
    assert (outcome.result, outcome.invoked, replayed, invoked) == ({"wrong": True}, True, 1, 1)
    assert outcome.effect_id != original.effect_id


@pytest.mark.asyncio
async def test_invocation_heartbeat_keeps_long_call_claimed(effect_env):
    sessions, make_run = effect_env
    make_run("run-fenced", owner="old-worker")
    registry = ToolRecoveryRegistry()
    registry.register("safe", "replay_safe")
    gateway = ToolEffectGateway(
        ToolEffectJournal(sessions), registry, poll_interval=0.005, lease_seconds=1
    )
    entered, release, invoked = asyncio.Event(), asyncio.Event(), 0

    async def slow_tool():
        nonlocal invoked
        invoked += 1
        entered.set()
        await release.wait()
        return {"ok": True}

    first = asyncio.create_task(
        execute_tool(
            gateway,
            run_id="run-fenced",
            owner="old-worker",
            tool_call_id="call-old",
            tool_name="safe",
            args={"q": 1},
            idempotency_key="fenced-key",
            invoke=slow_tool,
        )
    )
    await entered.wait()
    await asyncio.sleep(1.2)
    assert not RunJournal(sessions).claim("run-fenced", owner="new-worker", lease_seconds=300)
    assert invoked == 1
    release.set()
    assert await first == {"ok": True} and invoked == 1


def test_sqlite_atomic_recovery_claim_has_one_winner(effect_env):
    sessions, make_run = effect_env
    make_run("run-sqlite-cas")
    intent = begin_test_intent(
        ToolEffectJournal(sessions),
        "run-sqlite-cas",
        claim_owner="crashed",
        tool_call_id="sqlite-cas-call",
        tool_name="safe",
        args={"q": 1},
        lease_seconds=1,
    )
    expire_leases(sessions, "run-sqlite-cas", effect_id=intent.effect_id)
    barrier = Barrier(2)

    def claim(owner: str):
        barrier.wait()
        return ToolEffectJournal(sessions).claim_recovery_intent(
            intent.effect_id, recovery_owner=owner, lease_seconds=30
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, ("recovery-a", "recovery-b")))
    assert sum(result is not None for result in results) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["reconcile", "never_replay"])
async def test_expired_non_replay_intent_recovery(effect_env, mode):
    sessions, make_run = effect_env
    run_id = "run-reconcile" if mode == "reconcile" else "run-unknown"
    make_run(run_id)
    clock = MutableClock()
    registry = ToolRecoveryRegistry()
    reconciled = 0

    if mode == "reconcile":

        async def reconcile(intent):
            nonlocal reconciled
            reconciled += 1
            assert intent.redacted_args == {"amount": 8}
            return {"external_status": "already_applied"}

        registry.register("charge_account", "reconcile", reconciler=reconcile)
        tool_name, args, key = "charge_account", {"amount": 8}, "charge-key"
    else:
        assert registry.resolve("unregistered_write").policy == "never_replay"
        tool_name, args, key = "unregistered_write", {"target": "outside"}, "unknown-key"

    ledger = ToolEffectJournal(sessions, clock=clock)
    begin_test_intent(
        ledger,
        run_id,
        claim_owner="crashed-invocation",
        tool_call_id="old-call",
        tool_name=tool_name,
        args=args,
        recovery_policy=mode,
        idempotency_key=key,
        lease_seconds=1,
    )
    clock.advance(2)
    expire_leases(sessions, run_id, now=clock())
    assert RunJournal(sessions, clock=clock).claim(
        run_id, owner="recovery-worker", lease_seconds=300
    )
    invoked = 0

    async def must_not_execute():
        nonlocal invoked
        invoked += 1
        return {"wrong": True}

    gateway = ToolEffectGateway(ledger, registry)
    if mode == "reconcile":
        result = await execute_tool(
            gateway,
            run_id=run_id,
            owner="recovery-worker",
            tool_call_id="new-call",
            tool_name=tool_name,
            args=args,
            idempotency_key=key,
            invoke=must_not_execute,
        )
        assert (result, reconciled, invoked) == ({"external_status": "already_applied"}, 1, 0)
    else:
        with pytest.raises(ToolOutcomeUnknown):
            await execute_tool(
                gateway,
                run_id=run_id,
                owner="recovery-worker",
                tool_call_id="new-call",
                tool_name=tool_name,
                args=args,
                idempotency_key=key,
                invoke=must_not_execute,
            )
        assert invoked == 0
        with sessions() as db:
            assert db.get(ChatRun, run_id).status == "needs_attention"
        assert ledger_event_types(sessions, run_id=run_id, by_created=True) == [
            "intent",
            "recovery_claim",
            "unknown_outcome",
        ]
        with pytest.raises(ToolOutcomeUnknown):
            await execute_tool(
                gateway,
                run_id=run_id,
                owner="recovery-worker",
                tool_call_id="another-call",
                tool_name=tool_name,
                args=args,
                idempotency_key=key,
                invoke=must_not_execute,
            )


def test_result_commit_retry_is_idempotent_and_args_are_redacted(effect_env):
    sessions, make_run = effect_env
    make_run("run-result")
    ledger = ToolEffectJournal(sessions)
    prepared = begin_test_intent(
        ledger,
        "run-result",
        tool_call_id="call-result",
        tool_name="write",
        args={"path": "/tmp/a", "password": "super-secret"},
        recovery_policy="never_replay",
        idempotency_key="result-key",
    )
    first = ledger.commit_result(
        prepared.effect_id, run_owner="worker", claim_owner="invocation", result={"ok": True}
    )
    second = ledger.commit_result(
        prepared.effect_id, run_owner="worker", claim_owner="invocation", result={"ok": True}
    )
    assert first == second == {"ok": True}
    with sessions() as db:
        events = (
            db.query(ToolEffectLedger)
            .filter(ToolEffectLedger.effect_id == prepared.effect_id)
            .order_by(ToolEffectLedger.created_at)
            .all()
        )
        assert [event.event_type for event in events] == ["intent", "result"]
        assert events[0].redacted_args["password"] != "super-secret"
        assert "super-secret" not in str(events[0].redacted_args)
        assert len(events[0].args_hash) == 64


def test_concurrent_result_commit_retry_is_idempotent(effect_env):
    sessions, make_run = effect_env
    make_run("run-result-race")
    ledger = ToolEffectJournal(sessions)
    prepared = begin_test_intent(
        ledger,
        "run-result-race",
        claim_owner="same-claim",
        tool_call_id="result-race",
        args={"path": "/a"},
    )
    barrier = Barrier(2)

    def commit():
        barrier.wait(timeout=5)
        return ledger.commit_result(
            prepared.effect_id, run_owner="worker", claim_owner="same-claim", result={"ok": True}
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(lambda _index: commit(), range(2))) == [{"ok": True}, {"ok": True}]
    with sessions() as db:
        assert (
            db.query(ToolEffectLedger)
            .filter(
                ToolEffectLedger.effect_id == prepared.effect_id,
                ToolEffectLedger.event_type == "result",
            )
            .count()
            == 1
        )


def test_recovery_rejects_nested_withheld_arguments():
    intent = ToolIntent(
        effect_id="eff-nested-secret",
        result_id="result-nested-secret",
        run_id="run-nested-secret",
        operation_seq=1,
        tool_name="Read",
        tool_call_id="call-nested-secret",
        args_hash="hash",
        redacted_args={
            "request": {"steps": [{"command": {"_withheld": True, "sha256": "abc", "length": 3}}]}
        },
        idempotency_key="key",
        recovery_policy="replay_safe",
    )
    with pytest.raises(ToolEffectError, match="withheld sensitive free text"):
        _plain_replay_args(intent)
