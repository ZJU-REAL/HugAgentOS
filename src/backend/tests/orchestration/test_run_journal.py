"""Harness 4.1 durable ChatRun journal contracts."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest
from core.db.models import ChatMessage, ChatRun, ChatRunOperation, ChatSession
from core.runs.journal import RunAlreadyExists, RunJournal, RunLeaseLost, durable_run_binding
from tests.db_support import file_engine, session_factory
from tests.orchestration.conftest import UtcClock


@pytest.fixture()
def journal_env(tmp_path):
    engine = file_engine(tmp_path / "journal.sqlite")
    sessions = session_factory(engine)
    with sessions() as db:
        db.add(ChatSession(chat_id="chat-1", user_id="user-1", title="journal test"))
        db.commit()
    clock = UtcClock()
    yield RunJournal(sessions, clock=clock), sessions, clock
    engine.dispose()


def _accept(journal: RunJournal, suffix: str = "one", *, kind: str = "chat", snapshot: dict | None = ...):
    if snapshot is ...:
        snapshot = {
            "kind": kind,
            "worker_args": {
                "session_messages": [{"role": "user", "content": "hello"}],
                "effective_user_message": "hello",
                "raw_user_message": "hello",
                "context": {"user_id": "user-1"},
                "model_name": "test-model",
            },
        }
    return journal.accept(
        run_id=f"run_{suffix}",
        message_id=f"msg_{suffix}",
        chat_id="chat-1",
        user_id="user-1",
        request_payload={"kind": kind, "message": "hello"},
        recovery_snapshot=snapshot,
    )


def _get_run(sessions, run_id: str) -> ChatRun | None:
    with sessions() as db:
        row = db.get(ChatRun, run_id)
        if row is not None:
            _ = row.recovery_snapshot
        return row


def _get_ops(sessions, run_id: str) -> list[ChatRunOperation]:
    with sessions() as db:
        return (
            db.query(ChatRunOperation)
            .filter(ChatRunOperation.run_id == run_id)
            .order_by(ChatRunOperation.operation_seq)
            .all()
        )


def _append(journal: RunJournal, run_id: str, owner: str, op_type: str, phase: str, safety: str = "replayable"):
    return journal.append_operation(
        run_id, owner=owner, operation_type=op_type, phase=phase, safety=safety
    )


def _msg_writer(run, content: str, *, fail: bool = False):
    def _write(db):
        db.add(ChatMessage(message_id=run.message_id, chat_id=run.chat_id, role="assistant", content=content))
        if fail:
            db.flush()
            raise RuntimeError("simulated commit failure")

    return _write


def _committed_op(message_id: str | None = None) -> dict:
    op = {"operation_type": "message_committed", "phase": "message_committed", "safety": "side_effect_committed"}
    if message_id is not None:
        op["payload"] = {"message_id": message_id}
    return op


def test_accept_is_committed_before_any_worker_can_start(journal_env):
    journal, sessions, _clock = journal_env
    accepted = _accept(journal)

    row = _get_run(sessions, accepted.run_id)
    assert row is not None
    assert (row.status, row.run_phase, row.operation_seq, row.snapshot_version) == ("pending", "accepted", 0, 1)
    assert row.recovery_snapshot["kind"] == "chat"


@pytest.mark.asyncio
async def test_deterministic_binding_identity_admits_only_one_process(journal_env):
    _journal, sessions, _clock = journal_env
    kwargs = {
        "user_id": "user-1",
        "chat_id": "chat-batch",
        "kind": "batch_item",
        "external_id": "plan-1:0:0",
        "request_payload": {"plan_id": "plan-1", "item_index": 0},
        "session_factory": sessions,
        "binding_run_id": "run_batch_deterministic",
    }

    async with durable_run_binding(**kwargs) as first:
        assert first.run_id == "run_batch_deterministic"
        with pytest.raises(RunAlreadyExists):
            async with durable_run_binding(**kwargs):
                pytest.fail("duplicate batch admission unexpectedly entered")

    with sessions() as db:
        rows = db.query(ChatRun).filter(ChatRun.run_id == "run_batch_deterministic").all()
        assert len(rows) == 1
        assert rows[0].status == "completed"


@pytest.mark.asyncio
async def test_binding_scopes_call_logs_to_the_run_message(journal_env):
    from core.harness.log_context import current_message_id

    _journal, sessions, _clock = journal_env
    async with durable_run_binding(
        user_id="user-1", chat_id="chat-1", kind="personal_agent_task", external_id="task-1", session_factory=sessions
    ) as binding:
        logged_message_id = current_message_id.get()

    assert current_message_id.get() == ""
    assert _get_run(sessions, binding.run_id).message_id == logged_message_id
    assert logged_message_id.startswith("msg_")


def test_orphaned_plan_generation_stops_for_attention(journal_env):
    journal, sessions, clock = journal_env
    row = _accept(journal, "plan-generate-orphan", kind="plan_generate", snapshot={"kind": "plan_generate", "worker_args": {}})
    assert journal.claim(row.run_id, owner="dead", lease_seconds=10)
    clock.advance(11)

    assert [(item.run_id, item.action) for item in journal.recover()] == [(row.run_id, "needs_attention")]
    assert _get_run(sessions, row.run_id).status == "needs_attention"


def test_two_workers_racing_to_claim_have_exactly_one_winner(tmp_path):
    engine = file_engine(tmp_path / "claim-race.sqlite", timeout=10)
    sessions = session_factory(engine)
    clock = UtcClock()
    _accept(RunJournal(sessions, clock=clock), "race")
    barrier = Barrier(2)

    def claim(owner: str) -> bool:
        barrier.wait(timeout=5)
        return RunJournal(sessions, clock=clock).claim("run_race", owner=owner, lease_seconds=30)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, ("worker-a", "worker-b")))

    assert sorted(results) == [False, True]
    assert _get_run(sessions, "run_race").lease_owner in {"worker-a", "worker-b"}
    engine.dispose()


def test_expired_lease_can_be_taken_over_and_old_owner_is_fenced(journal_env):
    journal, sessions, clock = journal_env
    run = _accept(journal)
    assert journal.claim(run.run_id, owner="old", lease_seconds=30)

    clock.advance(31)
    assert journal.claim(run.run_id, owner="new", lease_seconds=30)
    with pytest.raises(RunLeaseLost):
        _append(journal, run.run_id, "old", "late_write", "pre_model")

    operation = _append(journal, run.run_id, "new", "model_dispatch", "model_inflight")
    assert operation.operation_seq == 1
    row = _get_run(sessions, run.run_id)
    assert (row.lease_owner, row.operation_seq) == ("new", 1)


def test_owner_is_fenced_at_the_exact_lease_expiry_boundary(journal_env):
    journal, _sessions, clock = journal_env
    run = _accept(journal, "exact-expiry")
    assert journal.claim(run.run_id, owner="old", lease_seconds=30)

    clock.advance(30)
    assert not journal.renew(run.run_id, owner="old", lease_seconds=30)
    with pytest.raises(RunLeaseLost):
        _append(journal, run.run_id, "old", "late_write", "pre_model")
    assert journal.claim(run.run_id, owner="new", lease_seconds=30)


def test_operations_and_snapshots_advance_monotonically_in_one_journal(journal_env):
    journal, sessions, _clock = journal_env
    run = _accept(journal)
    assert journal.claim(run.run_id, owner="worker", lease_seconds=60)

    first = _append(journal, run.run_id, "worker", "worker_started", "pre_model")
    second = _append(journal, run.run_id, "worker", "model_dispatch", "model_inflight")
    snapshot = journal.save_snapshot(
        run.run_id,
        owner="worker",
        phase="model_completed",
        snapshot={"assistant_content": "done", "message_id": run.message_id},
        safety="replayable",
    )

    assert (first.operation_seq, second.operation_seq, snapshot.operation_seq, snapshot.snapshot_version) == (1, 2, 3, 2)
    operations = _get_ops(sessions, run.run_id)
    assert [row.operation_seq for row in operations] == [1, 2, 3]
    assert operations[-1].snapshot_version == 2


def test_terminal_cas_rejects_late_worker_after_cancel(journal_env):
    journal, sessions, _clock = journal_env
    run = _accept(journal)
    assert journal.claim(run.run_id, owner="worker", lease_seconds=60)

    assert journal.cancel(run.run_id, reason="user cancelled")
    assert not journal.complete(run.run_id, owner="worker", status="completed", usage={"input_tokens": 1})

    row = _get_run(sessions, run.run_id)
    assert (row.status, row.failure_reason, row.lease_owner) == ("cancelled", "user cancelled", None)


def test_unowned_recovery_cannot_pause_a_run_with_a_live_lease(journal_env):
    journal, sessions, _clock = journal_env
    run = _accept(journal, "live-owner")
    assert journal.claim(run.run_id, owner="worker", lease_seconds=60)

    assert not journal.needs_attention(run.run_id, reason="stale recovery decision")

    row = _get_run(sessions, run.run_id)
    assert (row.status, row.lease_owner, row.operation_seq) == ("running", "worker", 0)


def test_business_write_and_terminal_cas_share_the_owner_transaction(journal_env):
    journal, sessions, clock = journal_env
    run = _accept(journal, "business-fence")
    assert journal.claim(run.run_id, owner="old", lease_seconds=30)

    clock.advance(31)
    assert journal.claim(run.run_id, owner="new", lease_seconds=30)

    assert not journal.complete(
        run.run_id, owner="old", status="completed",
        commit_effect=_msg_writer(run, "stale output"), committed_operation=_committed_op(run.message_id),
    )
    with sessions() as db:
        assert db.get(ChatMessage, run.message_id) is None

    assert journal.complete(
        run.run_id, owner="new", status="completed",
        commit_effect=_msg_writer(run, "owned output"), committed_operation=_committed_op(run.message_id),
    )
    with sessions() as db:
        assert db.get(ChatMessage, run.message_id).content == "owned output"
    assert [item.operation_type for item in _get_ops(sessions, run.run_id)] == ["message_committed", "run_completed"]


def test_commit_effect_failure_rolls_back_business_write_and_journal(journal_env):
    journal, sessions, _clock = journal_env
    run = _accept(journal, "atomic-rollback")
    assert journal.claim(run.run_id, owner="worker", lease_seconds=60)

    with pytest.raises(RuntimeError, match="simulated commit failure"):
        journal.complete(
            run.run_id, owner="worker", status="completed",
            commit_effect=_msg_writer(run, "must roll back", fail=True),
            committed_operation=_committed_op(),
        )

    with sessions() as db:
        row = db.get(ChatRun, run.run_id)
        assert (row.status, row.operation_seq) == ("running", 0)
        assert db.get(ChatMessage, run.message_id) is None


def test_projection_offsets_are_monotonic_across_lease_takeover(journal_env):
    journal, _sessions, clock = journal_env
    run = _accept(journal, "offset")
    assert journal.claim(run.run_id, owner="old", lease_seconds=30)
    assert journal.allocate_event_offset(run.run_id, owner="old") == 1
    assert journal.allocate_event_offset(run.run_id, owner="old") == 2

    clock.advance(31)
    assert journal.claim(run.run_id, owner="new", lease_seconds=30)
    with pytest.raises(RunLeaseLost):
        journal.allocate_event_offset(run.run_id, owner="old")
    assert journal.allocate_event_offset(run.run_id, owner="new") == 3
    assert journal.complete(run.run_id, owner="new", status="completed")
    assert journal.allocate_event_offset(run.run_id, terminal=True) == 4


def test_recovery_classifies_pre_model_model_snapshot_message_commit_and_unknown_tool(journal_env):
    journal, sessions, clock = journal_env

    accepted = _accept(journal, "accepted")
    runs = {"accepted": accepted}
    for suffix, owner, op_type, phase, safety in (
        ("pre", "dead-pre", "worker_started", "pre_model", "replayable"),
        ("model-inflight", "dead-inflight", "model_dispatch", "model_inflight", "replayable"),
        ("committed", "dead-commit", "message_committed", "message_committed", "side_effect_committed"),
        ("unknown", "dead-tool", "tool_result_observed", "tool_result_unknown", "unknown_side_effect"),
    ):
        run = _accept(journal, suffix)
        assert journal.claim(run.run_id, owner=owner, lease_seconds=10)
        _append(journal, run.run_id, owner, op_type, phase, safety)
        runs[suffix] = run

    model_done = _accept(journal, "model")
    assert journal.claim(model_done.run_id, owner="dead-model", lease_seconds=10)
    journal.save_snapshot(
        model_done.run_id, owner="dead-model", phase="model_completed", safety="replayable",
        snapshot={"assistant_content": "answer", "message_id": model_done.message_id},
    )

    clock.advance(11)
    decisions = {item.run_id: item for item in journal.recover()}

    assert decisions[accepted.run_id].action == "resume"
    assert decisions[runs["pre"].run_id].action == "resume"
    assert decisions[runs["model-inflight"].run_id].action == "needs_attention"
    assert decisions[model_done.run_id].action == "resume_from_snapshot"
    assert decisions[model_done.run_id].snapshot["assistant_content"] == "answer"
    assert decisions[runs["committed"].run_id].action == "completed"
    assert decisions[runs["unknown"].run_id].action == "needs_attention"

    assert _get_run(sessions, runs["committed"].run_id).status == "completed"
    attention = _get_run(sessions, runs["unknown"].run_id)
    assert (attention.status, attention.run_phase) == ("needs_attention", "needs_attention")
    assert attention.failure_reason == "unknown tool result requires recovery decision"
    assert [item.operation_type for item in _get_ops(sessions, runs["unknown"].run_id)] == [
        "tool_result_observed", "run_needs_attention",
    ]
    inflight = _get_run(sessions, runs["model-inflight"].run_id)
    assert inflight.status == "needs_attention"
    assert "model outcome is unknown" in inflight.failure_reason


def test_recovery_ignores_non_chat_runs_without_a_journal_snapshot(journal_env):
    journal, sessions, _clock = journal_env
    journal.accept(run_id="run-plan", message_id="msg-plan", chat_id="chat-1", user_id="user-1", request_payload={"kind": "plan_execute"})

    assert journal.recover() == []
    row = _get_run(sessions, "run-plan")
    assert (row.status, row.run_phase) == ("pending", "accepted")


def test_recovery_pauses_orphan_internal_tool_run_instead_of_leaving_it_live(journal_env):
    journal, sessions, _clock = journal_env
    journal.accept(
        run_id="run-internal-agent",
        message_id="msg-internal-agent",
        chat_id="chat-1",
        user_id="user-1",
        request_payload={"kind": "internal_job_agent", "job_id": "job-1"},
        recovery_snapshot={"kind": "internal_job_agent", "worker_args": {"context": {"enabled_mcps": ["web-search"]}}},
    )

    assert [(item.run_id, item.action) for item in journal.recover()] == [("run-internal-agent", "needs_attention")]
    row = _get_run(sessions, "run-internal-agent")
    assert row.status == "needs_attention"
    assert "owner-specific retry" in row.failure_reason


@pytest.mark.asyncio
async def test_durable_internal_binding_persists_tool_surface_for_effect_recovery(journal_env):
    _journal, sessions, _clock = journal_env
    expected_ctx = {"enabled_mcps": ["web-search"], "enabled_skills": ["research"], "model_name": "test-model"}

    async with durable_run_binding(
        user_id="user-1", chat_id="chat-1", kind="batch_item", external_id="plan-1:0:0",
        recovery_snapshot={"worker_args": {"context": expected_ctx}},
        session_factory=sessions, lease_seconds=60,
    ) as binding:
        row = _get_run(sessions, binding.run_id)
        assert row.recovery_snapshot["kind"] == "batch_item"
        assert row.recovery_snapshot["worker_args"]["context"] == expected_ctx


@pytest.mark.asyncio
async def test_durable_internal_binding_preserves_wrapped_unknown_tool_outcome(journal_env):
    _journal, sessions, _clock = journal_env
    from core.runs.tool_effects.errors import ToolOutcomeUnknown

    run_id = ""
    with pytest.raises(ExceptionGroup):
        async with durable_run_binding(
            user_id="user-1", chat_id="chat-1", kind="internal_job_agent", external_id="job-1:item-1:0",
            session_factory=sessions, lease_seconds=60,
        ) as binding:
            run_id = binding.run_id
            raise ExceptionGroup("AgentScope tool failure", [ToolOutcomeUnknown("effect-1")])

    row = _get_run(sessions, run_id)
    assert row.status == "needs_attention"
    assert "effect-1" in row.failure_reason


@pytest.mark.asyncio
async def test_durable_internal_binding_cancels_old_worker_without_cancelling_successor(journal_env):
    _journal, sessions, _clock = journal_env
    entered = asyncio.Event()
    observed_run_id = ""

    async def old_worker() -> None:
        nonlocal observed_run_id
        async with durable_run_binding(
            user_id="user-1", chat_id="chat-1", kind="batch_item", external_id="plan-1:0:0",
            session_factory=sessions, lease_seconds=60, heartbeat_interval=0.01,
        ) as binding:
            observed_run_id = binding.run_id
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(old_worker())
    await entered.wait()
    with sessions() as db:
        db.query(ChatRun).filter(ChatRun.run_id == observed_run_id).update(
            {"lease_expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)}
        )
        db.commit()
    assert RunJournal(sessions).claim(observed_run_id, owner="successor", lease_seconds=60)

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=1)
    row = _get_run(sessions, observed_run_id)
    assert (row.status, row.lease_owner) == ("running", "successor")


def test_recovered_tool_result_never_replays_the_original_model_prompt(journal_env):
    journal, sessions, _clock = journal_env
    run = _accept(journal, "recovered-tool-result")
    assert journal.claim(run.run_id, owner="tool-recovery", lease_seconds=60)
    _append(journal, run.run_id, "tool-recovery", "tool_result_committed", "tool_result_committed", "reconciled")
    assert journal.release(
        run.run_id, owner="tool-recovery", reason="effect recovered without a durable model continuation cursor"
    )

    assert [(item.run_id, item.action) for item in journal.recover()] == [(run.run_id, "needs_attention")]
    row = _get_run(sessions, run.run_id)
    assert row.status == "needs_attention"
    assert "automatic prompt replay is unsafe" in row.failure_reason


def test_legacy_live_chat_without_snapshot_pauses_for_manual_review(journal_env):
    journal, sessions, _clock = journal_env
    journal.accept(
        run_id="run-legacy-chat", message_id="msg-legacy-chat", chat_id="chat-1", user_id="user-1",
        request_payload={"message": "legacy request"},
    )
    with sessions() as db:
        db.query(ChatRun).filter(ChatRun.run_id == "run-legacy-chat").update({"run_phase": "legacy_unrecoverable"})
        db.commit()

    decisions = journal.recover()
    assert len(decisions) == 1
    assert decisions[0].action == "needs_attention"
    row = _get_run(sessions, "run-legacy-chat")
    assert row.status == "needs_attention"
    assert "legacy live run" in row.failure_reason
