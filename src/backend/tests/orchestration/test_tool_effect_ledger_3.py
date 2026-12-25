from tests.db_support import share_factory
from tests.orchestration.tool_effect_support import (
    Agent,
    AgentRuntimeState,
    ChatRun,
    FunctionTool,
    PermissionContext,
    PermissionMode,
    ReActConfig,
    RunJournal,
    ScheduledTask,
    SimpleNamespace,
    TextBlock,
    ToolCallBlock,
    ToolChunk,
    ToolEffectJournal,
    ToolEffectLedger,
    ToolEffectReceipt,
    ToolIntentCommitError,
    ToolOutcomeUnknown,
    ToolRecoveryRegistry,
    ToolResponse,
    ToolResultState,
    Toolkit,
    UserMsg,
    act_on_tool,
    begin_test_intent,
    durable_adapter,
    effect_env,
    json,
    ledger_event_types,
    make_tool_model,
    pytest,
    reconcile_scheduled_task_intent,
    recover_incomplete_tool_effects,
)


@pytest.mark.asyncio
async def test_scheduled_create_reconciliation_uses_exact_atomic_receipt(effect_env, monkeypatch):
    from extensions.mcp_servers.automation_task_mcp import impl

    sessions, make_run = effect_env
    make_run("run-scheduled-receipt")
    intent = begin_test_intent(
        ToolEffectJournal(sessions), "run-scheduled-receipt", claim_owner="scheduled-call",
        tool_call_id="scheduled-call", tool_name="create_scheduled_task",
        args={"cron_expression": "0 9 * * *", "prompt": "send report", "name": "daily"},
        recovery_policy="reconcile",
    ).intent
    with sessions() as db:
        db.add(ScheduledTask(
            task_id="pre-existing-same-content", user_id="user-1", task_type="prompt",
            prompt="send report", cron_expression="0 9 * * *", name="daily", status="active",
        ))
        db.commit()

    share_factory(monkeypatch, sessions)
    assert (await reconcile_scheduled_task_intent(intent)).outcome == "not_applied"

    create_kw = dict(user_id="user-1", cron_expression="0 9 * * *", prompt="send report", name="daily", tool_effect_id=intent.effect_id)
    result = impl.create_task(**create_kw)
    assert result["ok"] is True
    assert impl.create_task(**create_kw) == result
    after = await reconcile_scheduled_task_intent(intent)
    assert (after.outcome, after.result) == ("applied", result)
    with sessions() as db:
        assert db.query(ScheduledTask).count() == 2
        assert db.get(ToolEffectReceipt, intent.effect_id).result_payload == result


def test_embedded_secrets_and_free_text_are_not_persisted(effect_env):
    sessions, make_run = effect_env
    make_run("run-secrets")
    secret = "sk-123456789012345678901234567890"
    intent = begin_test_intent(
        ToolEffectJournal(sessions), "run-secrets", tool_call_id="secret-call", tool_name="Bash",
        args={
            "command": f"curl -H 'Authorization: Bearer {secret}' https://x",
            "url": f"https://example.test/?token={secret}",
        },
        recovery_policy="never_replay",
    )
    with sessions() as db:
        row = db.query(ToolEffectLedger).filter(
            ToolEffectLedger.effect_id == intent.effect_id, ToolEffectLedger.event_type == "intent"
        ).one()
        assert secret not in json.dumps(row.redacted_args)
        assert row.redacted_args["command"]["_withheld"] is True
        assert "[REDACTED]" in row.redacted_args["url"]


@pytest.mark.asyncio
async def test_missing_run_binding_fails_closed_before_tool_invocation(effect_env):
    sessions, _make_run = effect_env
    middleware = durable_adapter(sessions)
    agent = SimpleNamespace(state=SimpleNamespace(run_id=None, journal_owner=None))
    invoked = 0

    async def tool(**_kwargs):
        nonlocal invoked
        invoked += 1
        yield ToolResponse(content=[TextBlock(text="wrong")])

    with pytest.raises(ToolIntentCommitError):
        await act_on_tool(middleware, agent, "x", "Read", tool)
    assert invoked == 0


@pytest.mark.asyncio
async def test_middleware_leaves_adapter_exception_pending_for_recovery(effect_env):
    sessions, make_run = effect_env
    make_run("run-tool-failure")
    agent = SimpleNamespace(state=SimpleNamespace(run_id="run-tool-failure", journal_owner="worker", tool_effect_links={}))

    async def broken(**_kwargs):
        if False:
            yield None
        raise RuntimeError("adapter exploded")

    with pytest.raises(ToolOutcomeUnknown) as raised:
        await act_on_tool(durable_adapter(sessions), agent, "failure-call", "Read", broken)
    assert isinstance(raised.value.__cause__, RuntimeError)
    assert ledger_event_types(sessions) == ["intent"]


@pytest.mark.asyncio
async def test_cancelled_run_settles_pending_intent_without_delayed_replay(effect_env):
    sessions, make_run = effect_env
    make_run("run-cancelled-effect")
    registry = ToolRecoveryRegistry()
    invoked = 0

    async def replay(_intent):
        nonlocal invoked
        invoked += 1
        return {"should_not": "run"}

    registry.register("Read", "replay_safe", replayer=replay)
    ledger = ToolEffectJournal(sessions)
    begin_test_intent(ledger, "run-cancelled-effect", claim_owner="dead-call", tool_call_id="cancelled-call", args={"path": "/workspace/a.txt"})
    assert RunJournal(sessions).cancel("run-cancelled-effect", reason="user cancelled")

    decisions = await recover_incomplete_tool_effects(journal=ledger, registry=registry)
    assert [item.action for item in decisions] == ["terminal_unknown"] and invoked == 0
    with sessions() as db:
        run = db.get(ChatRun, "run-cancelled-effect")
        assert (run.status, run.run_phase) == ("cancelled", "cancelled")
    assert ledger_event_types(sessions, run_id="run-cancelled-effect") == ["intent", "unknown_outcome"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("run_id", "call_id", "tool_name", "input_json", "error_text", "expected_policy"),
    [
        pytest.param("run-tool-error-response", "error-response-call", "Read", "{}", "tool rejected input", None, id="registered_tool_error"),
        pytest.param(
            "run-unregistered-tool-error", "unregistered-error-call", "remote_resource_lookup",
            '{"resource":"missing-or-private"}', "Remote API returned 404: resource not found or not authorized", "never_replay",
            id="unregistered_tool_explicit_error",
        ),
    ],
)
async def test_middleware_commits_error_tool_response_as_failure(
    effect_env, run_id, call_id, tool_name, input_json, error_text, expected_policy
):
    sessions, make_run = effect_env
    make_run(run_id)
    agent = SimpleNamespace(state=SimpleNamespace(run_id=run_id, journal_owner="worker", tool_effect_links={}))

    async def failed_response(**_kwargs):
        yield ToolResponse(content=[TextBlock(text=error_text)], state=ToolResultState.ERROR)

    output = await act_on_tool(durable_adapter(sessions), agent, call_id, tool_name, failed_response, input_json=input_json)
    assert output[-1].state == ToolResultState.ERROR
    if expected_policy is not None:
        assert error_text in str(output[-1].content)
    with sessions() as db:
        events = db.query(ToolEffectLedger).order_by(ToolEffectLedger.event_id).all()
        assert [event.event_type for event in events] == ["intent", "failure"]
        if expected_policy is not None:
            assert events[0].recovery_policy == expected_policy
            assert error_text in str(events[-1].result_payload)


@pytest.mark.asyncio
async def test_agentscope_middleware_commits_intent_before_call_and_replays_same_shape(effect_env):
    sessions, make_run = effect_env
    make_run("run-middleware")
    middleware = durable_adapter(sessions)
    agent = SimpleNamespace(state=SimpleNamespace(run_id="run-middleware", journal_owner="worker"))
    invoked, saw_durable_intent = 0, False

    async def execute_once(**_kwargs):
        nonlocal invoked, saw_durable_intent
        invoked += 1
        saw_durable_intent = ledger_event_types(sessions, run_id="run-middleware") == ["intent"]
        block = TextBlock(text="same SSE-compatible result")
        yield ToolChunk(content=[block], state=ToolResultState.RUNNING)
        yield ToolResponse(content=[block], state=ToolResultState.SUCCESS)

    first = await act_on_tool(middleware, agent, "provider-call-1", "Read", execute_once, input_json='{"path":"/workspace/a.txt"}')

    async def must_not_execute(**_kwargs):
        nonlocal invoked
        invoked += 1
        yield ToolResponse(content=[TextBlock(text="wrong")])

    replayed = await act_on_tool(middleware, agent, "provider-call-1", "Read", must_not_execute, input_json='{"path":"/workspace/a.txt"}')
    assert saw_durable_intent is True and invoked == 1
    assert [type(item) for item in first] == [ToolChunk, ToolResponse]
    assert [type(item) for item in replayed] == [ToolChunk, ToolResponse]
    assert replayed[-1].state == ToolResultState.SUCCESS
    assert replayed[-1].content[0].text == "same SSE-compatible result"


@pytest.mark.asyncio
async def test_real_agentscope_public_reply_commits_intent_before_adapter(effect_env):
    sessions, make_run = effect_env
    make_run("run-public-agent")
    saw_intent, invoked = False, 0

    async def probe(value: int) -> ToolChunk:
        """Return a test value."""
        nonlocal saw_intent, invoked
        invoked += 1
        saw_intent = ledger_event_types(sessions, run_id="run-public-agent") == ["intent"]
        return ToolChunk(content=[TextBlock(text=f"value={value}")], state=ToolResultState.SUCCESS)

    model = make_tool_model(
        [([ToolCallBlock(id="public-call", name="probe", input='{"value":7}')], False), ([TextBlock(text="done")], True)],
        model_name="tool-then-answer", expected_tool="probe",
    )
    agent = Agent(
        name="ledger-public-seam", system_prompt="Use the probe tool once.", model=model,
        toolkit=Toolkit(tools=[FunctionTool(probe)]), middlewares=[durable_adapter(sessions)],
        state=AgentRuntimeState(run_id="run-public-agent", journal_owner="worker", permission_context=PermissionContext(mode=PermissionMode.BYPASS)),
        react_config=ReActConfig(max_iters=2),
    )
    reply = await agent.reply(UserMsg(name="user", content="run probe"))
    assert (reply.get_text_content(), invoked, saw_intent) == ("done", 1, True)
    assert ledger_event_types(sessions) == ["intent", "result"]
