from tests.orchestration.tool_effect_support import (
    Barrier,
    Base,
    ChatSession,
    MutableClock,
    QueuePool,
    RunJournal,
    ThreadPoolExecutor,
    ToolEffectGateway,
    ToolEffectJournal,
    ToolEffectLedger,
    ToolIdempotencyConflict,
    ToolIntentCommitError,
    ToolOutcomeUnknown,
    ToolRecoveryRegistry,
    asyncio,
    begin_test_intent,
    create_engine,
    effect_env,
    expire_leases,
    ledger_event_types,
    pytest,
    sessionmaker,
)


def _registry(name: str, policy: str, **kw) -> ToolRecoveryRegistry:
    reg = ToolRecoveryRegistry()
    reg.register(name, policy, **kw)
    return reg


@pytest.mark.asyncio
async def test_intent_commit_failure_never_calls_tool_function():
    invoked = 0

    class BrokenJournal:
        def begin_intent(self, **_kwargs):
            raise ToolIntentCommitError("database unavailable")

    async def tool():
        nonlocal invoked
        invoked += 1
        return {"ok": True}

    gateway = ToolEffectGateway(BrokenJournal(), ToolRecoveryRegistry())
    with pytest.raises(ToolIntentCommitError):
        await gateway.execute(
            run_id="run-1", owner="worker", tool_call_id="call-1",
            tool_name="write", args={"path": "/tmp/a"}, invoke=tool,
        )
    assert invoked == 0


@pytest.mark.asyncio
async def test_timeout_leaves_outcome_pending_for_policy_recovery(effect_env):
    sessions, make_run = effect_env
    make_run("run-timeout-unknown")
    gateway = ToolEffectGateway(
        ToolEffectJournal(sessions), _registry("remote_write", "reconcile", reconciler=lambda _intent: None)
    )

    async def timed_out():
        raise TimeoutError("response deadline exceeded")

    with pytest.raises(ToolOutcomeUnknown) as raised:
        await gateway.execute(
            run_id="run-timeout-unknown", owner="worker", tool_call_id="timeout-call",
            tool_name="remote_write", args={"value": 1}, invoke=timed_out,
        )
    assert isinstance(raised.value.__cause__, TimeoutError)
    assert ledger_event_types(sessions, run_id="run-timeout-unknown") == ["intent"]


@pytest.mark.asyncio
async def test_concurrent_same_idempotency_key_executes_once(effect_env):
    sessions, make_run = effect_env
    make_run("run-concurrent")
    gateway = ToolEffectGateway(ToolEffectJournal(sessions), _registry("safe_read", "replay_safe"), poll_interval=0.005)
    invoked = 0

    async def tool():
        nonlocal invoked
        invoked += 1
        await asyncio.sleep(0.05)
        return {"value": 42}

    async def call():
        return await gateway.execute(
            run_id="run-concurrent", owner="worker", tool_call_id="provider-call-a",
            tool_name="safe_read", args={"query": "same"}, idempotency_key="stable-key", invoke=tool,
        )

    first, second = await asyncio.gather(call(), call())
    assert first == second == {"value": 42} and invoked == 1
    assert ledger_event_types(sessions, by_created=True) == ["intent", "result"]


@pytest.mark.parametrize("same_key", [True, False], ids=["same_key_prepares_one", "distinct_calls_commit_both"])
def test_sqlite_concurrent_intent_preparation(effect_env, same_key):
    sessions, make_run = effect_env
    run_id = "run-sqlite-same-key" if same_key else "run-sqlite-distinct"
    make_run(run_id)
    barrier = Barrier(2)

    def prepare(suffix: str):
        barrier.wait()
        kw = (
            dict(claim_owner=f"claim-{suffix}", tool_call_id="same-provider-call", args={"path": "/workspace/a.txt"}, idempotency_key="sqlite-same-key")
            if same_key
            else dict(claim_owner=f"claim-{suffix}", tool_call_id=f"provider-{suffix}", args={"path": f"/workspace/{suffix}.txt"})
        )
        return begin_test_intent(ToolEffectJournal(sessions), run_id, **kw)

    with ThreadPoolExecutor(max_workers=2) as pool:
        decisions = list(pool.map(prepare, ("a", "b")))
    if same_key:
        assert sorted(item.action for item in decisions) == ["execute", "wait"]
        assert len({item.effect_id for item in decisions}) == 1
    else:
        assert [item.action for item in decisions] == ["execute", "execute"]
        assert len({item.effect_id for item in decisions}) == 2


@pytest.mark.asyncio
async def test_slow_tools_do_not_hold_database_connections_during_io(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'one-connection.sqlite'}",
        connect_args={"check_same_thread": False},
        poolclass=QueuePool, pool_size=1, max_overflow=0, pool_timeout=1,
    )
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    with sessions() as db:
        db.add_all([ChatSession(chat_id=f"pool-chat-{s}", user_id="pool-user", title=s) for s in ("a", "b")])
        db.commit()
    journal = RunJournal(sessions)
    for s in ("a", "b"):
        journal.accept(
            run_id=f"pool-run-{s}", message_id=f"pool-message-{s}", chat_id=f"pool-chat-{s}",
            user_id="pool-user", request_payload={"kind": "test"}, recovery_snapshot={"kind": "test"},
        )
        assert journal.claim(f"pool-run-{s}", owner=f"pool-owner-{s}", lease_seconds=30)

    gateway = ToolEffectGateway(ToolEffectJournal(sessions), _registry("slow_read", "replay_safe"))
    active, max_active = 0, 0

    async def slow_tool():
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.1)
        active -= 1
        return {"ok": True}

    async def call(s: str):
        return await gateway.execute(
            run_id=f"pool-run-{s}", owner=f"pool-owner-{s}", tool_call_id=f"pool-call-{s}",
            tool_name="slow_read", args={"suffix": s}, invoke=slow_tool,
        )

    try:
        assert await asyncio.wait_for(asyncio.gather(call("a"), call("b")), timeout=2) == [{"ok": True}, {"ok": True}]
        assert max_active == 2
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_distinct_provider_calls_with_same_args_are_distinct_effects(effect_env):
    sessions, make_run = effect_env
    make_run("run-distinct")
    gateway = ToolEffectGateway(ToolEffectJournal(sessions), _registry("write", "never_replay"))
    invoked = 0

    async def tool():
        nonlocal invoked
        invoked += 1
        return {"call": invoked}

    first = await gateway.execute(run_id="run-distinct", owner="worker", tool_call_id="call-a", tool_name="write", args={"path": "/same"}, invoke=tool)
    second = await gateway.execute(run_id="run-distinct", owner="worker", tool_call_id="call-b", tool_name="write", args={"path": "/same"}, invoke=tool)
    assert (first, second, invoked) == ({"call": 1}, {"call": 2}, 2)


@pytest.mark.asyncio
async def test_parallel_distinct_tools_commit_both_results_on_sqlite(effect_env):
    sessions, make_run = effect_env
    make_run("run-parallel-distinct")
    gateway = ToolEffectGateway(ToolEffectJournal(sessions), _registry("Read", "replay_safe"))
    entered, both_entered = 0, asyncio.Event()

    async def tool(value: str):
        nonlocal entered
        entered += 1
        if entered == 2:
            both_entered.set()
        await both_entered.wait()
        return {"value": value}

    async def call(suffix: str):
        return await gateway.execute(
            run_id="run-parallel-distinct", owner="worker", tool_call_id=f"parallel-{suffix}",
            tool_name="Read", args={"path": f"/{suffix}"}, invoke=lambda: tool(suffix),
        )

    assert await asyncio.gather(call("a"), call("b")) == [{"value": "a"}, {"value": "b"}]
    with sessions() as db:
        assert db.query(ToolEffectLedger).filter(ToolEffectLedger.event_type == "result").count() == 2


def test_sqlite_concurrent_distinct_result_commits_are_retried(effect_env):
    sessions, make_run = effect_env
    make_run("run-concurrent-results")
    ledger = ToolEffectJournal(sessions)
    intents = [
        begin_test_intent(
            ledger, "run-concurrent-results", claim_owner=f"claim-{s}", tool_call_id=f"result-{s}", args={"path": f"/{s}"}
        )
        for s in ("a", "b")
    ]
    barrier = Barrier(2)

    def commit(index: int):
        barrier.wait()
        return ToolEffectJournal(sessions).commit_result(
            intents[index].effect_id, run_owner="worker", claim_owner=f"claim-{'ab'[index]}", result={"value": "ab"[index]}
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(commit, (0, 1))) == [{"value": "a"}, {"value": "b"}]


@pytest.mark.asyncio
async def test_explicit_key_is_principal_scoped_and_rejects_different_arguments(effect_env):
    sessions, make_run = effect_env
    make_run("run-key-a", owner="worker-a")
    make_run("run-key-b", owner="worker-b")
    gateway = ToolEffectGateway(ToolEffectJournal(sessions), _registry("safe", "replay_safe"))
    invoked = 0

    async def tool():
        nonlocal invoked
        invoked += 1
        return {"ok": True}

    await gateway.execute(run_id="run-key-a", owner="worker-a", tool_call_id="call-a", tool_name="safe", args={"value": 1}, idempotency_key="global-key", invoke=tool)
    result = await gateway.execute(run_id="run-key-b", owner="worker-b", tool_call_id="call-b", tool_name="safe", args={"value": 1}, idempotency_key="global-key", invoke=tool)
    assert result == {"ok": True} and invoked == 1
    with pytest.raises(ToolIdempotencyConflict):
        await gateway.execute(run_id="run-key-b", owner="worker-b", tool_call_id="call-c", tool_name="safe", args={"value": 2}, idempotency_key="global-key", invoke=tool)

    make_run("run-key-other-user", owner="worker-other", user_id="user-2", chat_id="chat-2")
    other_result = await gateway.execute(run_id="run-key-other-user", owner="worker-other", tool_call_id="call-other", tool_name="safe", args={"value": 1}, idempotency_key="global-key", invoke=tool)
    assert other_result == {"ok": True} and invoked == 2


@pytest.mark.asyncio
async def test_expired_replay_safe_intent_is_replayed(effect_env):
    sessions, make_run = effect_env
    make_run("run-replay")
    clock = MutableClock()
    registry = _registry("safe_read", "replay_safe")
    ledger = ToolEffectJournal(sessions, clock=clock)
    first = begin_test_intent(
        ledger, "run-replay", claim_owner="crashed-invocation", tool_call_id="old-provider-call",
        tool_name="safe_read", args={"query": "recover me"}, idempotency_key="recover-key", lease_seconds=1,
    )
    assert first.action == "execute"
    clock.advance(2)
    expire_leases(sessions, "run-replay", now=clock())
    assert RunJournal(sessions, clock=clock).claim("run-replay", owner="recovery-worker", lease_seconds=300)
    invoked = 0

    async def tool():
        nonlocal invoked
        invoked += 1
        return {"replayed": True}

    result = await ToolEffectGateway(ledger, registry).execute(
        run_id="run-replay", owner="recovery-worker", tool_call_id="new-provider-call",
        tool_name="safe_read", args={"query": "recover me"}, idempotency_key="recover-key", invoke=tool,
    )
    assert result == {"replayed": True} and invoked == 1
